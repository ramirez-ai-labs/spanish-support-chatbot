"""core.retrieval: the market check, the query embedding, and the score threshold."""

from collections.abc import Sequence

import pytest

from adapters.shared.hash_embedder import HashEmbedder
from core.retrieval import (
    FOLLOW_UP_CHARS,
    RetrievedChunk,
    Retriever,
    UnknownMarket,
    merge,
    retrieval_queries,
)


class RecordingEmbedder(HashEmbedder):
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.passages = 0

    def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return super().embed_query(text)

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        self.passages += len(texts)
        return super().embed_passages(texts)


class RecordingStore:
    def __init__(self, scores: Sequence[float] = (0.9, 0.85, 0.7)) -> None:
        self.calls: list[tuple[list[str], int, str]] = []
        self.scores = scores

    def search(
        self, vector: Sequence[float], markets: Sequence[str], k: int, model: str
    ) -> list[RetrievedChunk]:
        self.calls.append((list(markets), k, model))
        return [RetrievedChunk("d", markets[0], "t", ("h",), "c", s) for s in self.scores]


def test_searches_the_market_plus_all_with_the_query_embedding() -> None:
    embedder, store = RecordingEmbedder(), RecordingStore()
    Retriever(embedder, store, {"MX", "US"}, k=4).retrieve("¿Cuánto cuesta?", "MX")
    assert store.calls == [(["MX", "all"], 4, embedder.model)]
    assert embedder.queries == ["¿Cuánto cuesta?"] and embedder.passages == 0


@pytest.mark.parametrize("market", ["CO", "mx", "all", ""])
def test_an_unknown_market_is_refused_before_any_search(market: str) -> None:
    store = RecordingStore()
    with pytest.raises(UnknownMarket):
        Retriever(HashEmbedder(), store, {"MX", "US"}).retrieve("hola", market)
    assert store.calls == []


def test_chunks_below_the_threshold_are_dropped() -> None:
    retriever = Retriever(HashEmbedder(), RecordingStore(), {"MX"}, min_score=0.8)
    assert [hit.score for hit in retriever.retrieve("hola", "MX")] == [0.9, 0.85]


def test_nothing_above_the_threshold_means_no_sources() -> None:
    retriever = Retriever(HashEmbedder(), RecordingStore((0.6, 0.5)), {"MX"}, min_score=0.8)
    assert retriever.retrieve("¿Cuál es la capital de Francia?", "MX") == []


def chunk(doc_id: str, score: float = 0.9) -> RetrievedChunk:
    return RetrievedChunk(doc_id, "MX", "t", ("h",), doc_id, score)


def test_a_first_message_or_a_long_one_is_searched_alone() -> None:
    long = "x" * (FOLLOW_UP_CHARS + 1)
    assert retrieval_queries("¿Y cuánto tarda?", None) == ("¿Y cuánto tarda?",)
    assert retrieval_queries(long, "¿Cómo abro una cuenta?") == (long,)


def test_a_short_follow_up_is_searched_with_the_previous_question_first_then_alone() -> None:
    assert retrieval_queries("abrie cuenta nueva", "como bloqueo mi tarjeta") == (
        "como bloqueo mi tarjeta\nabrie cuenta nueva",
        "abrie cuenta nueva",
    )


def test_merge_takes_each_search_in_turn_by_rank_and_keeps_every_chunk_once() -> None:
    glued = [chunk("bloqueo", 0.90), chunk("seguridad", 0.86), chunk("contacto", 0.85)]
    alone = [chunk("privacidad", 0.87), chunk("seguridad", 0.86), chunk("abrir-cuenta", 0.85)]
    merged = merge([glued, alone])
    assert [c.doc_id for c in merged] == [
        "bloqueo",
        "privacidad",
        "seguridad",
        "contacto",
        "abrir-cuenta",
    ]  # the topic switch's chunk stays, though it scores below the old topic's


def test_merge_of_one_search_is_that_search() -> None:
    hits = [chunk("a"), chunk("b")]
    assert merge([hits]) == hits
    assert merge([]) == []
