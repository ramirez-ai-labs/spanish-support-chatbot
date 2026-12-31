"""Chat orchestration: retrieval for the visitor's market, then one model call, streamed (ADR 0007).

With a market, the question's nearest policy chunks go to the model after the stable system
prompt, and the reply starts with a `Sources` event naming them. Without one, the model answers
alone, as before M2: the chat page sends a market from #89, which makes it required.

Personal data is redacted first (ADR 0008): `prepare` runs before the stream starts, and `reply`
accepts only its `Redacted` result, so retrieval, the query vector and the model never see the raw
text. The answer is scanned as it streams, holding back its last 64 characters, so an ID the model
writes never reaches the page whole.

With tools (ADR 0008), the signed-in caller's tools are offered, and the reply is an agent loop:
the model may ask for tools, the core runs them after the provider's own access checks, and calls
the model again with the results, up to MAX_STEPS calls. A question that needs no tool is still
one call, streamed. When the model asks for an action, nothing runs: it becomes a proposal
(`core.actions`), the answer ends with the server's summary and a `Confirm` event, and the customer
decides with a button.

With handoff rules (ADR 0008), each message is checked for a reason to offer a person
(`core.handoff`): no model call decides it. An answer that finds one ends with a `Handoff` event;
past the conversation's token cap, the model isn't called at all.

With sessions (ADR 0008), `prepare` also opens the conversation: it loads while the NER runs, then
numbers the placeholders, so a value keeps its `<TYPE_n>` on every turn. The model gets the last
turns as its own user and model messages, and a completed answer is saved as the next turn.
Memory is a convenience and redaction isn't: if the store can't be reached the answer goes on
without history and nothing is saved, while a failed redaction still refuses the message.

Each step is one span (OpenTelemetry API only, which is cloud-free), so time to first token breaks
down by stage. Spans carry sizes, scores, counts and timings, never message or chunk text. Every
model call also writes one usage record, after the answer has streamed.
"""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from core.actions import Actions
from core.handoff import (
    TOKEN_CAP_REPLY,
    Handoff,
    HandoffRules,
    Reason,
    assess,
    count_tokens,
    over_token_cap,
)
from core.identity import ANONYMOUS, Caller
from core.ports import LLMProvider, ToolProvider, UsageSink
from core.redaction import Found, Redacted, Redactor, summary, unredacted
from core.retrieval import RetrievedChunk, Retriever, merge, retrieval_queries
from core.safety import ContentBlocked
from core.sessions import PendingAction, Session, SessionConflict, SessionRefused, Sessions, Turn
from core.tools import ToolError, ToolRequest, ToolSpec, ToolStep
from core.usage import LLMUsage, Outcome, TokenUsage

tracer = trace.get_tracer(__name__)
logger = logging.getLogger(__name__)


class UnexpectedToolRequest(Exception):
    """The model asked for a tool though none was offered. Fails the answer like any model error."""


# Kept identical across calls so the prefix can be cached once prompt caching is wired in.
SYSTEM_PROMPT = (
    "Eres el asistente de soporte de un banco ficticio para clientes hispanohablantes. "
    "Responde siempre en español, de forma breve, clara y amable. "
    "Si no sabes algo o la pregunta requiere acceso a la cuenta del cliente, dilo y ofrece "
    "comunicar al cliente con un agente humano. "
    "Si el cliente pregunta por sus tarjetas y tienes una herramienta para consultarlas, úsala y "
    "responde con lo que devuelva: es información de su cuenta, no hace falta que esté en las "
    "fuentes. Nombra cada tarjeta solo por sus últimos 4 dígitos. Si no tienes esa herramienta, "
    "pídele que inicie sesión. "
    "Para bloquear una tarjeta o abrir un ticket, usa su herramienta si la tienes, cada vez que "
    "el cliente lo pida, aunque ya la hayas usado antes en la conversación: el botón para "
    "confirmar solo aparece cuando la usas, así que nunca lo menciones sin usarla. Si no la "
    "tienes, no menciones ningún botón: pídele que inicie sesión y, mientras tanto, dale los "
    "pasos que indiquen las fuentes. "
    "Desde este chat no se puede desbloquear una tarjeta: si el cliente lo pide, díselo y dale "
    "los pasos que indiquen las fuentes. "
    "Nunca digas que una acción ya está hecha. "
    "Cuando el mensaje traiga fuentes, responde solo con lo que dicen. Si no cubren la pregunta, "
    "o son «ninguna», di que no tienes esa información y ofrece comunicar al cliente con un "
    "agente humano; no la completes con lo que sepas por tu cuenta. No cites las fuentes por "
    "número: el cliente las ve debajo de tu respuesta. "
    "Si el cliente solo saluda, salúdalo y pregúntale en qué puedes ayudar. "
    "Nunca pidas números completos de tarjeta, contraseñas ni documentos de identidad. "
    "Los marcadores como <PERSON_1> o <MX_CURP_1> son datos protegidos del cliente: no los "
    "repitas ni intentes adivinar qué ocultan."
)

# The agent loop's limits (ADR 0008): at most MAX_STEPS model calls per answer, and no tool round
# once the calls so far took MAX_TURN_INPUT_TOKENS; past either, the answer ends with this.
MAX_STEPS = 5
MAX_TURN_INPUT_TOKENS = 30_000
STEP_LIMIT_REPLY = "No pude completar esa consulta. ¿Quieres que te comunique con un agente?"

# What the prompt is made of, recorded by name (never content) with each call.
PROMPT_PARTS = ("system", "user")
PROMPT_PARTS_WITH_CONTEXT = ("system", "context", "user")

# Session loads run here, beside the NER. A load is one short read, so a few threads keep up with
# the 20 requests an instance serves at once.
_SESSION_LOADS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="session-load")

MAX_MESSAGE_CHARS = 2000


class KnowledgeUnavailable(Exception):
    """Retrieval failed (e.g. the knowledge store is unreachable). The chat stops rather than
    answering without the market's policy. Carries no detail: the cause can quote the question."""


@dataclass(frozen=True)
class Source:
    """One policy section the answer is based on, as the page shows it. No IDs or scores."""

    title: str
    section: str
    market: str


@dataclass(frozen=True)
class Sources:
    """The first event of a reply with a market: what the model was given, even if nothing."""

    sources: tuple[Source, ...]


@dataclass(frozen=True)
class Confirm:
    """The last event of an answer that proposed an action: the customer's button (ADR 0008).

    The summary is the server's, from the tool's own template, and was also the answer's last text.
    """

    action_id: str
    summary: str


@dataclass(frozen=True)
class Prepared:
    """A message ready for `reply`: redacted, with its conversation when sessions are on."""

    redacted: Redacted
    session: Session | None = None  # None: no sessions, or the store couldn't be reached


def prompt_parts(history: bool, context: bool) -> tuple[str, ...]:
    """The prompt's parts by name, in order: what usage records say it was made of."""
    return (
        "system",
        *(("history",) if history else ()),
        *(("context",) if context else ()),
        "user",
    )


def sources_for(chunks: Sequence[RetrievedChunk]) -> Sources:
    """One entry per section, in retrieval order: a long section's pieces show once."""
    seen: dict[Source, None] = {}
    for chunk in chunks:
        seen.setdefault(Source(chunk.title, " > ".join(chunk.heading_path), chunk.market))
    return Sources(tuple(seen))


def user_message(question: str, chunks: Sequence[RetrievedChunk]) -> str:
    """The question after its sources, so the system prompt stays the same on every call."""
    if not chunks:
        return f"Fuentes: ninguna.\n\nPregunta del cliente: {question}"
    blocks = [
        f"[{i}] {chunk.title} — {' > '.join(chunk.heading_path)}\n{chunk.content}"
        for i, chunk in enumerate(chunks, start=1)
    ]
    return "Fuentes:\n\n" + "\n\n".join(blocks) + f"\n\nPregunta del cliente: {question}"


class ChatService:
    def __init__(
        self,
        llm: LLMProvider,
        usage: UsageSink | None = None,
        cloud: str = "local",
        retriever: Retriever | None = None,
        redactor: Redactor | None = None,
        sessions: Sessions | None = None,
        tools: ToolProvider | None = None,
        actions: Actions | None = None,
        handoff: HandoffRules | None = None,
    ):
        self._llm = llm
        self._tools = tools
        self._actions = actions
        self._handoff = handoff
        self._usage = usage
        self._cloud = cloud
        self._retriever = retriever
        self._redactor = redactor
        self._sessions = sessions

    def redact(self, text: str) -> Redacted:
        """The message with its personal data replaced, before anything else reads it.

        CPU-bound (spaCy): call it off the event loop. Raises `core.pii.DetectorUnavailable` if
        the detector fails, and the caller refuses the message: unredacted text goes no further.
        Without a redactor (tests, local runs) the text passes as it is; the API refuses to start
        that way on a cloud.
        """
        found = self._find(text)
        return found.redact() if found is not None else unredacted(text)

    def prepare(
        self,
        text: str,
        caller: Caller,
        session_id: str | None = None,
        market: str | None = None,
    ) -> Prepared:
        """The message redacted, with the caller's conversation when sessions are on.

        The session loads in another thread while the NER runs, then numbers the placeholders. A
        session ID that's unknown, expired or malformed starts a new conversation, and so does one
        that belongs to someone else: signing in or out mid-conversation starts afresh, as ADR 0008
        says, and nobody learns whose it was. So does one about another market. Raises as `redact`
        does; a store that can't be reached only costs the history. CPU-bound and blocking: call it
        off the event loop.
        """
        if self._sessions is None:
            return Prepared(self.redact(text))
        loading = _SESSION_LOADS.submit(
            self._open_session, caller, session_id, market, otel_context.get_current()
        )
        found = self._find(text)  # if it raises, the load finishes on its own and is dropped
        session = loading.result()
        if found is None:
            return Prepared(unredacted(text), session)
        numbering = self._sessions.numbering(session) if session is not None else None
        return Prepared(found.redact(numbering), session)

    def _find(self, text: str) -> Found | None:
        if self._redactor is None:
            return None
        # record_exception=False: a detector error can quote the text.
        with tracer.start_as_current_span(
            "chat.redaction", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("redaction.stage", "input")
            try:
                found = self._redactor.find(text)
            except Exception as exc:
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute("error.type", type(exc).__name__)
                raise
            counts = Counter(s.entity_type for s in found.spans)
            span.set_attribute("redaction.count", len(found.spans))
            span.set_attribute("redaction.types", sorted(counts))
            return found

    def _open_session(
        self,
        caller: Caller,
        session_id: str | None,
        market: str | None,
        parent: otel_context.Context,
    ) -> Session | None:
        assert self._sessions is not None
        attached = otel_context.attach(parent)  # this thread's span joins the request's trace
        try:
            with tracer.start_as_current_span(
                "chat.session_load", record_exception=False, set_status_on_exception=False
            ) as span:
                refused = False
                try:
                    session = self._sessions.open(caller, session_id, market)
                except SessionRefused:
                    session, refused = self._sessions.start(caller, market), True
                    logger.info("session_refused")  # someone else's: a new one, and no detail
                except Exception as exc:  # SessionUnavailable, or anything else from the store
                    cause = type(exc.__cause__ or exc).__name__
                    logger.warning("session_unavailable type=%s", cause)
                    span.set_status(Status(StatusCode.ERROR))
                    span.set_attribute("error.type", cause)
                    return None
                # Never the ID: whoever holds it can write to an anonymous conversation.
                span.set_attribute("session.new", session.version == 0)
                span.set_attribute("session.refused", refused)
                span.set_attribute("session.turns", len(session.turns))
                return session
        finally:
            otel_context.detach(attached)

    def _save(self, session: Session) -> None:
        """Stores the finished turn. It never fails a chat: the answer has already been shown."""
        assert self._sessions is not None
        with tracer.start_as_current_span(
            "chat.session_save", record_exception=False, set_status_on_exception=False
        ) as span:
            try:
                self._sessions.save(session)
            except SessionConflict:
                # Another request on this conversation saved first, or it expired and was swept:
                # this turn isn't kept, and the next request carries on from what was stored.
                logger.info("session_conflict")
                span.set_attribute("session.conflict", True)
            except Exception as exc:
                cause = type(exc.__cause__ or exc).__name__
                logger.warning("session_save_error type=%s", cause)
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute("error.type", cause)

    async def reply(
        self,
        redacted: Redacted,
        market: str | None = None,
        session: Session | None = None,
        caller: Caller = ANONYMOUS,
    ) -> AsyncIterator[str | Sources | Confirm | Handoff]:
        """Streams the answer's text, after a `Sources` event when the market is retrieved from.

        Without a market or a retriever, the model answers alone. The market must already be a
        known one; the API refuses others before streaming. With a session, the model gets its
        last turns, and an answer that completes is saved as the next one.

        With tools, this is the agent loop (ADR 0008): the caller's tools are offered, and when the
        model asks for some, they run and the model is called again with the results, up to
        MAX_STEPS calls and MAX_TURN_INPUT_TOKENS across them. A question that needs no tool is
        still one call. Every call is its own span and usage record. An action the model asks for
        ends the answer with its summary and a `Confirm` event instead, once proposed; a proposal
        that's refused goes back to the model as the call's result.

        With handoff rules, an answer that finds a reason to offer a person ends with a `Handoff`
        event, after its text.
        """
        message = redacted.text
        history = tuple(session.turns) if session is not None else ()
        if self._handoff is not None and over_token_cap(session, self._handoff):
            # The conversation's budget is spent: no model call, a person instead.
            yield TOKEN_CAP_REPLY
            yield self._offer(session, "token_cap")
            if session is not None and self._sessions is not None:
                session.add_turn(redacted, TOKEN_CAP_REPLY)
                await asyncio.to_thread(self._save, session)
            return
        retrieved: list[RetrievedChunk] | None = None
        vector: list[float] | None = None
        prompt = message
        if market is not None and self._retriever is not None:
            queries = retrieval_queries(message, history[-1].question if history else None)
            retrieved, vector = await self._retrieve(queries, market)
            prompt = user_message(message, retrieved)
            yield sources_for(retrieved)
        handoff: Reason | None = None
        if self._handoff is not None:
            found = None if retrieved is None else bool(retrieved)
            handoff = assess(session, message, vector, found, self._handoff)
        parts = prompt_parts(history=bool(history), context=retrieved is not None)
        tools = tuple(self._tools.list_tools(caller)) if self._tools is not None else ()

        answer: list[str] = []  # what the visitor saw, which is what the session keeps
        steps: list[ToolStep] = []
        input_tokens = 0
        proposed_action = False
        for step in range(1, MAX_STEPS + 1):
            request: ToolRequest | None = None
            tokens = TokenUsage()
            call_parts = (
                *parts,
                *(("tools",) if tools else ()),
                *(("tool_results",) if steps else ()),
            )
            gap = bool(answer) and not answer[-1][-1:].isspace()  # text after a tool round
            async for item in self._call_model(
                prompt, history, tools, tuple(steps), call_parts, tokens, step
            ):
                if isinstance(item, ToolRequest):
                    request = item
                    continue
                if gap:
                    item, gap = " " + item, False
                answer.append(item)
                yield item
            input_tokens += tokens.input_tokens
            if request is None:
                break
            proposed = await self._propose(caller, session, request)
            if isinstance(proposed, PendingAction):
                # Nothing runs: the customer decides with a button. The summary is the server's.
                summary = (
                    " " if answer and not answer[-1][-1:].isspace() else ""
                ) + proposed.summary
                answer.append(summary)
                yield summary
                yield Confirm(proposed.id, proposed.summary)
                proposed_action = True
                break
            if step == MAX_STEPS or input_tokens >= MAX_TURN_INPUT_TOKENS:
                # Never a sixth call, or one past the budget: the model may be looping.
                logger.info("agent_limit steps=%d input_tokens=%d", step, input_tokens)
                limit = (" " if answer else "") + STEP_LIMIT_REPLY
                answer.append(limit)
                yield limit
                handoff = handoff or "agent_limit"
                break
            results = await self._run_tools(caller, tools, request, proposed or {})
            steps.append(ToolStep(request, results))

        if self._handoff is not None:
            count_tokens(session, input_tokens)
            if over_token_cap(session, self._handoff):
                handoff = handoff or "token_cap"
            # One button per answer: an action's confirmation comes first.
            if handoff is not None and not proposed_action:
                yield self._offer(session, handoff)

        # Only a completed answer becomes a turn: a blocked, failed or abandoned one is never kept.
        if session is not None and self._sessions is not None:
            session.add_turn(redacted, "".join(answer))
            await asyncio.to_thread(self._save, session)

    def _offer(self, session: Session | None, reason: Reason) -> Handoff:
        """Records that a person was offered, so accepting it is allowed (`core.handoff`)."""
        trace.get_current_span().set_attribute("chat.handoff_reason", reason)
        logger.info("handoff_offered reason=%s", reason)
        if session is not None and session.handoff_reference is None:
            session.handoff_offered = reason
        return Handoff(reason)

    async def _call_model(
        self,
        prompt: str,
        history: tuple[Turn, ...],
        tools: tuple[ToolSpec, ...],
        steps: tuple[ToolStep, ...],
        parts: tuple[str, ...],
        tokens: TokenUsage,
        step: int,
    ) -> AsyncIterator[str | ToolRequest]:
        """One model call: its text, scanned as it streams, then its ToolRequest if it made one."""
        outcome: Outcome = "incomplete"  # stays so if the client leaves mid-stream
        # Without a redactor (tests, local runs) there's nothing to scan for and no placeholders.
        scanner = self._redactor.output_scanner() if self._redactor is not None else None
        ttft_ms: int | None = None
        blocked: tuple[str, ...] = ()
        # record_exception=False: the exception message can quote the user's text.
        with tracer.start_as_current_span(
            "chat.model", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("gen_ai.request.model", self._llm.model)
            span.set_attribute("chat.message_chars", len(prompt))
            span.set_attribute("chat.step", step)
            span.set_attribute("chat.tools_offered", len(tools))
            start = time.perf_counter()
            chunks = 0
            shown = False
            request: ToolRequest | None = None
            try:
                async for delta in self._llm.stream(
                    SYSTEM_PROMPT, prompt, usage=tokens, history=history, tools=tools, steps=steps
                ):
                    if isinstance(delta, ToolRequest):
                        if not tools:  # none offered, to this caller: a provider fault
                            raise UnexpectedToolRequest()
                        request = delta
                        continue
                    if chunks == 0:
                        ttft_ms = round((time.perf_counter() - start) * 1000)
                        span.set_attribute("llm.time_to_first_token_ms", ttft_ms)
                    chunks += 1
                    # A pattern scan of ~100 characters takes 1-2 ms: on the loop, not a thread.
                    released = scanner.feed(delta) if scanner is not None else delta
                    if released:
                        if not shown:  # what the visitor waits for: after the hold-back
                            shown = True
                            span.set_attribute(
                                "chat.time_to_first_text_ms",
                                round((time.perf_counter() - start) * 1000),
                            )
                        yield released
                if scanner is not None and (rest := scanner.finish()):
                    if not shown:  # a short answer is released whole, at the end
                        span.set_attribute(
                            "chat.time_to_first_text_ms",
                            round((time.perf_counter() - start) * 1000),
                        )
                    yield rest
                outcome = "done"
                if request is not None:
                    span.set_attribute("chat.tool_calls", len(request.calls))
                    yield request
            except ContentBlocked as exc:
                outcome, blocked = "blocked", exc.categories
                span.set_attribute("chat.blocked_stage", exc.stage)
                span.set_attribute("chat.blocked_categories", list(exc.categories))
                raise
            except Exception as exc:
                outcome = "error"
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute("error.type", type(exc).__name__)
                raise
            finally:
                if scanner is not None:
                    span.set_attribute("redaction.output_count", sum(scanner.counts.values()))
                    if scanner.counts:  # types and counts, never the values
                        logger.info("pii_redacted stage=output types=%s", summary(scanner.counts))
                span.set_attribute("llm.output_chunks", chunks)
                span.set_attribute("gen_ai.usage.input_tokens", tokens.input_tokens)
                span.set_attribute("gen_ai.usage.output_tokens", tokens.output_tokens)
                if self._usage is not None:
                    context = span.get_span_context()
                    record = LLMUsage(
                        cloud=self._cloud,
                        model=self._llm.model,
                        purpose="chat",
                        prompt_parts=parts,
                        tokens=tokens,
                        latency_ms=round((time.perf_counter() - start) * 1000),
                        ttft_ms=ttft_ms,
                        outcome=outcome,
                        trace_id=f"{context.trace_id:032x}" if context.is_valid else None,
                        blocked_categories=blocked,
                    )
                    # Shielded: if the client disconnects and the request is cancelled, the row
                    # is still written.
                    await asyncio.shield(self._usage.record(record))

    async def _propose(
        self, caller: Caller, session: Session | None, request: ToolRequest
    ) -> PendingAction | dict[int, Mapping[str, Any]] | None:
        """The model's first action call as a proposal, or, if it was refused, each action call's
        result by its position. None when the model asked for no action."""
        if self._actions is None:
            return None
        names = self._actions.names
        indexed = [(i, call) for i, call in enumerate(request.calls) if call.name in names]
        if not indexed:
            return None
        first, call = indexed[0]
        with tracer.start_as_current_span(
            "chat.action_proposal", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("tool.name", call.name)
            context = span.get_span_context()
            trace_id = f"{context.trace_id:032x}" if context.is_valid else None
            reason: str
            try:
                pending = await self._actions.propose(caller, session, call, trace_id)
            except ToolError as exc:
                reason = exc.reason
            except Exception as exc:  # the store: nothing was offered
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute("error.type", type(exc).__name__)
                reason = "action_unavailable"
            else:
                span.set_attribute("tool.outcome", "proposed")
                logger.info("action_proposed name=%s", call.name)
                return pending
            span.set_attribute("tool.outcome", reason)
            logger.info("action_refused name=%s outcome=%s", call.name, reason)
            # One proposal per answer: any other action call in the round isn't looked at.
            refused: dict[int, Mapping[str, Any]] = {i: {"error": "not_run"} for i, _ in indexed}
            refused[first] = {"error": reason}
            return refused

    async def _run_tools(
        self,
        caller: Caller,
        tools: tuple[ToolSpec, ...],
        request: ToolRequest,
        settled: Mapping[int, Mapping[str, Any]],
    ) -> tuple[Mapping[str, Any], ...]:
        """Runs each call the model made, in order, and returns one result per call.

        Only an offered tool runs, through the provider, which checks the caller's tier again, and
        never as confirmed: an action can't run from here. A call that doesn't run gets an error
        code the model can see; `settled` already has those for refused proposals, by position.
        Results are masked data, scanned like the answer before the model reads them. Spans and
        logs name the tool and its outcome, never the arguments.
        """
        offered = {spec.name for spec in tools}
        results: list[Mapping[str, Any]] = []
        for position, call in enumerate(request.calls):
            if position in settled:
                results.append(settled[position])
                continue
            name = call.name if call.name in offered else "unknown"  # the model's text otherwise
            with tracer.start_as_current_span(
                "chat.tool", record_exception=False, set_status_on_exception=False
            ) as span:
                span.set_attribute("tool.name", name)
                start = time.perf_counter()
                result: Mapping[str, Any]
                if name == "unknown" or self._tools is None:
                    result = {"error": "unknown_tool"}
                else:
                    try:
                        result = (await self._tools.call(caller, call.name, call.arguments)).content
                        result = self._scan_result(result)
                    except ToolError as exc:
                        result = {"error": exc.reason}
                    except Exception as exc:  # the store, or the scan: the tool didn't answer
                        span.set_status(Status(StatusCode.ERROR))
                        span.set_attribute("error.type", type(exc).__name__)
                        result = {"error": "tool_unavailable"}
                outcome = str(result.get("error", "ok"))
                span.set_attribute("tool.outcome", outcome)
                span.set_attribute("tool.latency_ms", round((time.perf_counter() - start) * 1000))
                logger.info("tool_call name=%s outcome=%s", name, outcome)
                results.append(result)
        return tuple(results)

    def _scan_result(self, value: Any) -> Any:
        """The tool result with every string scanned like the answer: results are untrusted."""
        if self._redactor is None:
            return value
        if isinstance(value, str):
            scanner = self._redactor.output_scanner()
            return scanner.feed(value) + scanner.finish()
        if isinstance(value, Mapping):
            return {key: self._scan_result(item) for key, item in value.items()}
        if isinstance(value, list | tuple):
            return [self._scan_result(item) for item in value]
        return value

    async def _retrieve(
        self, queries: Sequence[str], market: str
    ) -> tuple[list[RetrievedChunk], list[float]]:
        """The merged chunks, and the message's own query vector (the last query is the message
        alone) for the handoff check."""
        assert self._retriever is not None
        retriever = self._retriever

        def search(query: str) -> tuple[list[float], list[RetrievedChunk]]:
            vector = retriever.embed(query)
            return vector, retriever.search(vector, market)

        # record_exception=False: a store error can quote the query.
        with tracer.start_as_current_span(
            "chat.retrieval", record_exception=False, set_status_on_exception=False
        ) as span:
            span.set_attribute("chat.market", market)
            span.set_attribute("retrieval.follow_up", len(queries) > 1)
            span.set_attribute("retrieval.k", self._retriever.k)
            span.set_attribute("retrieval.min_score", self._retriever.min_score)
            try:
                # Embedding is CPU work and the store call blocks: off the event loop, so other
                # streams on this instance keep flowing.
                searched = [await asyncio.to_thread(search, query) for query in queries]
                chunks = merge([hits for _, hits in searched])
            except Exception as exc:
                span.set_status(Status(StatusCode.ERROR))
                span.set_attribute("error.type", type(exc).__name__)
                raise KnowledgeUnavailable() from exc
            span.set_attribute("retrieval.chunks", len(chunks))
            if chunks:
                top = max(chunk.score for chunk in chunks)
                span.set_attribute("retrieval.top_score", round(top, 4))
            return chunks, searched[-1][0]
