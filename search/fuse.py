"""Reciprocal rank fusion (RRF). Only the rank of each item in each list counts; raw scores are never compared."""
from typing import Hashable, Iterable, Sequence

RRF_K = 60


def rrf(rankings: Sequence[Iterable[Hashable]], k: int = RRF_K) -> list:
    """Fuse ranked lists. Returns [(item, score)] best first, score = sum over lists of 1 / (k + rank).

    Rank is 1-based. An item that appears twice in one list keeps its first (best) rank. Ties keep the order in
    which the items were first seen, so the result is deterministic.
    """
    if k < 0:
        raise ValueError("k must be >= 0")
    scores: dict = {}
    order: dict = {}
    for ranking in rankings:
        seen = set()
        rank = 0
        for item in ranking:
            if item in seen:
                continue
            seen.add(item)
            rank += 1
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
            order.setdefault(item, len(order))
    return sorted(scores.items(), key=lambda kv: (-kv[1], order[kv[0]]))
