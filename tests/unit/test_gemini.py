"""GeminiLLM's client settings and retry; its behavior is in the LLMProvider contract suite."""

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from adapters.shared import gemini


def test_the_client_has_a_timeout_so_a_stalled_stream_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    class Client:
        def __init__(self, **kwargs: Any) -> None:
            seen.update(kwargs)

    monkeypatch.setattr(gemini.genai, "Client", Client)
    gemini.GeminiLLM(api_key="test-key")

    assert seen["http_options"].timeout == gemini.TIMEOUT_MS
    assert 0 < gemini.TIMEOUT_MS <= 60_000  # well under Cloud Run's 300 s request timeout


# --- retry on a busy free tier ------------------------------------------------------------------

QUOTED = "texto del cliente que el proveedor citó"  # a provider error can quote the request


def _chunk(text: str) -> gemini.types.GenerateContentResponse:
    return gemini.types.GenerateContentResponse(
        candidates=[
            gemini.types.Candidate(
                content=gemini.types.Content(role="model", parts=[gemini.types.Part(text=text)])
            )
        ]
    )


def _error(code: int) -> gemini.errors.APIError:
    body = {"error": {"code": code, "message": QUOTED, "status": "UNAVAILABLE"}}
    cls = gemini.errors.ServerError if code >= 500 else gemini.errors.ClientError
    return cls(code, body)


def _llm(monkeypatch: pytest.MonkeyPatch, attempts: list[list[Any]]) -> tuple[Any, list[int]]:
    """A GeminiLLM whose calls play `attempts` in order: each a list of chunks or errors to raise.

    An error first in the list is raised when the call is made (connecting); later, mid-stream.
    """
    calls: list[int] = []

    async def generate_content_stream(**_: Any) -> Any:
        script = attempts[len(calls)]
        calls.append(1)
        if script and isinstance(script[0], Exception):
            raise script[0]

        async def chunks() -> Any:
            for item in script:
                if isinstance(item, Exception):
                    raise item
                yield item

        return chunks()

    class Client:
        def __init__(self, **_: Any) -> None:
            self.aio = SimpleNamespace(
                models=SimpleNamespace(generate_content_stream=generate_content_stream)
            )

    monkeypatch.setattr(gemini.genai, "Client", Client)
    monkeypatch.setattr(gemini, "RETRY_DELAY_S", 0)
    return gemini.GeminiLLM(api_key="test-key"), calls


async def _collect(llm: Any) -> list[Any]:
    return [item async for item in llm.stream("system", "¿Cómo bloqueo mi tarjeta?")]


@pytest.mark.parametrize("code", [429, 503])
def test_a_busy_model_is_retried_once_before_the_first_chunk(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, code: int
) -> None:
    llm, calls = _llm(
        monkeypatch, [[_error(code)], [_chunk("Hola"), _chunk(", ¿en qué te ayudo?")]]
    )

    with caplog.at_level(logging.WARNING, logger=gemini.__name__):
        assert asyncio.run(_collect(llm)) == ["Hola", ", ¿en qué te ayudo?"]

    assert len(calls) == 2
    assert f"llm_retry code={code}" in caplog.text
    assert QUOTED not in caplog.text  # the code only, never the provider's message


def test_a_failure_on_the_first_chunk_is_retried_too(monkeypatch: pytest.MonkeyPatch) -> None:
    # The stream opened, then failed before anything reached the caller: still safe to retry.
    llm, calls = _llm(monkeypatch, [[_chunk(""), _error(503)], [_chunk("Hola")]])

    assert asyncio.run(_collect(llm)) == ["Hola"]
    assert len(calls) == 2


def test_a_second_failure_reaches_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    llm, calls = _llm(monkeypatch, [[_error(503)], [_error(503)]])

    with pytest.raises(gemini.errors.ServerError):
        asyncio.run(_collect(llm))
    assert len(calls) == 2  # one retry, not a loop


@pytest.mark.parametrize("code", [400, 403, 500])
def test_other_errors_are_not_retried(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    llm, calls = _llm(monkeypatch, [[_error(code)], [_chunk("never sent")]])

    with pytest.raises(gemini.errors.APIError):
        asyncio.run(_collect(llm))
    assert len(calls) == 1


def test_a_failure_after_text_was_sent_is_never_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    # A retry now would show the visitor the start of the answer twice.
    llm, calls = _llm(monkeypatch, [[_chunk("Para bloquear"), _error(503)], [_chunk("dup")]])
    got: list[Any] = []

    async def run() -> None:
        async for item in llm.stream("system", "¿Cómo bloqueo mi tarjeta?"):
            got.append(item)

    with pytest.raises(gemini.errors.ServerError):
        asyncio.run(run())
    assert got == ["Para bloquear"]
    assert len(calls) == 1
