"""Retrieval for one question in one market (ADR 0007, #87).

The visitor's market must be one from knowledge/markets.yaml; docs for `all` markets are always
included. Chunks scoring below `min_score` are dropped, so a question the docs don't cover gets
no sources, and the model says it doesn't know instead of guessing. e5's scores bunch together
(roughly 0.8 to 0.95), so the threshold comes from data, not a guess: the smoke set's run (#86)
found out-of-scope questions scoring above some correct matches, so no threshold separates them
yet (docs/build-log.md). It's set from config (RETRIEVAL_MIN_SCORE) only to drop clear noise; the
prompt's rule to answer only from the sources does the rest.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from core.knowledge import ALL
from core.ports import Embedder, KnowledgeStore

DEFAULT_K = 4

# A message this short, after an earlier turn, may be a follow-up («¿Y cuánto tarda?»), which needs
# the previous question for its topic, or a new topic («abrir cuenta nueva»), which the previous
# question would drown out. No model call decides which: both are searched, and the model gets the
# top k of each (`retrieval_queries`, `merge`). M4's eval set measures the cut-off.
FOLLOW_UP_CHARS = 60


class UnknownMarket(ValueError):
    """The market isn't in knowledge/markets.yaml. Safe to show: it's the caller's own input."""


@dataclass(frozen=True)
class RetrievedChunk:
    doc_id: str
    market: str
    title: str
    heading_path: tuple[str, ...]
    content: str
    score: float  # cosine similarity, 1.0 is identical


def retrieval_queries(message: str, previous_question: str | None) -> tuple[str, ...]:
    """What retrieval searches: the message, and for a short follow-up the previous question with
    it, first. Both are redacted. The model still gets the message alone, after its sources."""
    if previous_question is not None and len(message) <= FOLLOW_UP_CHARS:
        return (f"{previous_question}\n{message}", message)
    return (message,)


def merge(results: Sequence[Sequence[RetrievedChunk]]) -> list[RetrievedChunk]:
    """Each search's chunks, taken in turn by rank (the first search's first), each chunk once.

    Not by score: a topic switch's chunk can score below the old topic's even when it's the one
    the visitor asked about, so keeping the best k by score or by rank fusion each lost a case
    that keeping all of them doesn't (ADR 0008, amended 2026-12-09). So up to k chunks per search.
    """
    merged: dict[tuple[str, tuple[str, ...], str], RetrievedChunk] = {}
    for rank in range(max((len(hits) for hits in results), default=0)):
        for hits in results:
            if rank < len(hits):
                hit = hits[rank]
                merged.setdefault((hit.doc_id, hit.heading_path, hit.content), hit)
    return list(merged.values())


class Retriever:
    def __init__(
        self,
        embedder: Embedder,
        store: KnowledgeStore,
        markets: Collection[str],
        min_score: float = 0.0,  # off by default; the API sets it from config
        k: int = DEFAULT_K,
    ) -> None:
        self._embedder = embedder
        self._store = store
        self._markets = frozenset(markets)
        self.min_score = min_score
        self.k = k

    def retrieve(self, question: str, market: str) -> list[RetrievedChunk]:
        return self.search(self.embed(question), market)

    def embed(self, question: str) -> list[float]:
        """The question's query vector. Handoff compares it with earlier ones (ADR 0008)."""
        return self._embedder.embed_query(question)

    def search(self, vector: Sequence[float], market: str) -> list[RetrievedChunk]:
        if market not in self._markets:
            raise UnknownMarket(market)
        hits = self._store.search(vector, [market, ALL], self.k, self._embedder.model)
        return [hit for hit in hits if hit.score >= self.min_score]
