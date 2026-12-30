"""Gemini adapter for the LLMProvider port (google-genai SDK, free-tier AI Studio key)."""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence

from google import genai
from google.genai import errors, types
from opentelemetry import trace

from core.safety import ContentBlocked
from core.sessions import Turn
from core.tools import ToolCall, ToolRequest, ToolSpec, ToolStep
from core.usage import TokenUsage

logger = logging.getLogger(__name__)

# Strictest threshold on every category: block anything rated LOW or above. Gemini has no separate
# violence category: threats fall under harassment, and how-to-harm under dangerous content.
# Tested against banking questions about theft, threats, anger, fraud and lost cards: none blocked.
SAFETY_SETTINGS = [
    types.SafetySetting(category=category, threshold=types.HarmBlockThreshold.BLOCK_LOW_AND_ABOVE)
    for category in (
        types.HarmCategory.HARM_CATEGORY_HATE_SPEECH,
        types.HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
        types.HarmCategory.HARM_CATEGORY_HARASSMENT,
        types.HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
    )
]

# Finish reasons that mean the answer was stopped by a filter, not finished.
BLOCKED_FINISH_REASONS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII"}

# Free-tier Flash-Lite: ~0.5 s to first token with thinking at "minimal", where Flash 3.8 took
# over a minute on the free tier. gemini-2.5-* is closed to new keys. The M4 bakeoff picks the
# final model; override with GEMINI_MODEL meanwhile.
DEFAULT_MODEL = "gemini-3.5-flash-lite"

# Longest wait to connect, or for the next chunk of a streamed answer. A stalled stream otherwise
# holds the request until Cloud Run's 300 s timeout, and one instance serves 20 requests at most.
# A timeout ends the answer with the usual model_unavailable error.
TIMEOUT_MS = 30_000

# A busy free tier answers 503 (overloaded) or 429 (rate limited), and the same request usually
# works a moment later. One retry, and only before anything reached the caller, so a visitor never
# sees text twice. A timeout isn't retried: it has already waited TIMEOUT_MS.
RETRY_CODES = frozenset({429, 503})
RETRY_DELAY_S = 1.0


class GeminiLLM:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is empty; set it in .env (see .env.example)")
        self._client = genai.Client(
            api_key=api_key, http_options=types.HttpOptions(timeout=TIMEOUT_MS)
        )
        self.model = model

    async def stream(
        self,
        system: str,
        user_message: str,
        usage: TokenUsage | None = None,
        history: Sequence[Turn] = (),
        tools: Sequence[ToolSpec] = (),
        steps: Sequence[ToolStep] = (),
    ) -> AsyncIterator[str | ToolRequest]:
        config = types.GenerateContentConfig(
            system_instruction=system,
            # Thinking as low as the model allows on the hot path: it adds latency and tokens to
            # time to first token. Gemini 3 ignores thinking_budget=0, so use the level.
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
            safety_settings=SAFETY_SETTINGS,
            tools=declarations(tools),
            # The core runs tools, after its own checks (ADR 0008); the SDK must never run one.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        sent = contents(user_message, history, steps)
        for attempt in (1, 2):
            started = False
            try:
                async for item in self._stream_once(config, sent, usage):
                    started = True
                    yield item
                return
            except errors.APIError as exc:
                if started or attempt == 2 or exc.code not in RETRY_CODES:
                    raise
                # The code only: a provider's message can quote the request.
                logger.warning("llm_retry code=%s", exc.code)
                trace.get_current_span().set_attribute("llm.retry_code", exc.code)
                await asyncio.sleep(RETRY_DELAY_S)

    async def _stream_once(
        self,
        config: types.GenerateContentConfig,
        sent: list[types.Content],
        usage: TokenUsage | None,
    ) -> AsyncIterator[str | ToolRequest]:
        chunks = await self._client.aio.models.generate_content_stream(
            model=self.model, contents=sent, config=config
        )
        # The model's whole turn, part by part as streamed: its function calls carry thought
        # signatures, which Gemini needs back unchanged on the next call.
        parts: list[types.Part] = []
        async for chunk in chunks:
            # Counts arrive on the stream's chunks; the last one has the totals for the call.
            # prompt_token_count includes cached tokens; candidates excludes thinking.
            meta = chunk.usage_metadata
            if usage is not None and meta is not None:
                usage.input_tokens = meta.prompt_token_count or usage.input_tokens
                usage.cached_tokens = meta.cached_content_token_count or usage.cached_tokens
                usage.output_tokens = meta.candidates_token_count or usage.output_tokens
                usage.thinking_tokens = meta.thoughts_token_count or usage.thinking_tokens
            feedback = chunk.prompt_feedback
            if feedback is not None and feedback.block_reason is not None:
                raise ContentBlocked("input", (feedback.block_reason.name,))
            for candidate in (chunk.candidates or [])[:1]:  # one candidate is requested
                for part in (candidate.content.parts if candidate.content else None) or []:
                    parts.append(part)
                    if part.text and not part.thought:
                        yield part.text
                reason = candidate.finish_reason
                if reason is not None and reason.name in BLOCKED_FINISH_REASONS:
                    raise ContentBlocked("output", _flagged_categories(candidate) or (reason.name,))
        calls = tuple(
            ToolCall(
                name=part.function_call.name or "", arguments=dict(part.function_call.args or {})
            )
            for part in parts
            if part.function_call is not None
        )
        if calls:
            yield ToolRequest(calls=calls, turn=types.Content(role="model", parts=parts))


def declarations(tools: Sequence[ToolSpec]) -> types.ToolListUnion | None:
    """The tools as Gemini function declarations; None offers none, as before tools existed."""
    if not tools:
        return None
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=spec.name,
                    description=spec.description,
                    # A tool without arguments declares none: Gemini rejects an empty schema.
                    parameters_json_schema=dict(spec.parameters) or None,
                )
                for spec in tools
            ]
        )
    ]


def contents(
    user_message: str, history: Sequence[Turn], steps: Sequence[ToolStep]
) -> list[types.Content]:
    """Earlier turns as Gemini's own messages, this question, then this message's tool steps."""
    sent = [
        content
        for turn in history
        for content in (
            types.Content(role="user", parts=[types.Part(text=turn.question)]),
            types.Content(role="model", parts=[types.Part(text=turn.answer)]),
        )
    ]
    sent.append(types.Content(role="user", parts=[types.Part(text=user_message)]))
    for step in steps:
        turn = step.request.turn
        if not isinstance(turn, types.Content):
            raise TypeError("A tool step's turn must be the one this adapter returned")
        called = [part.function_call for part in turn.parts or [] if part.function_call]
        sent.append(turn)  # unchanged, thought signatures included
        sent.append(
            types.Content(
                role="user",
                parts=[
                    # Each result answers its call by ID, so parallel calls can't be mixed up.
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=call.id, name=call.name, response=dict(result)
                        )
                    )
                    for call, result in zip(called, step.results, strict=True)
                ],
            )
        )
    return sent


def _flagged_categories(candidate: types.Candidate) -> tuple[str, ...]:
    """The categories Gemini blocked on, or rated above negligible, as short names."""
    ratings = candidate.safety_ratings or []
    flagged = [
        r.category.name.removeprefix("HARM_CATEGORY_")
        for r in ratings
        if r.category is not None
        and (r.blocked or (r.probability is not None and r.probability.name != "NEGLIGIBLE"))
    ]
    return tuple(sorted(set(flagged)))
