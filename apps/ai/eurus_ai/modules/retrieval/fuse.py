"""Weighted reciprocal rank fusion (RRF) over a list of channels (step 8 design, section 12.1; MBD ADR-235).

Each channel (meaning search, word search; a graph channel in step 19) gives a ranked list of chunk ids. A chunk earns
`weight / (k + rank)` from every list it is in, ranks counted from 1. A chunk high in both lists wins; a chunk high in
only one still gets through. Only the RANKS count, never the channels' raw numbers, so two channels with different
scales (a cosine, a keyword rank) can be merged fairly.

RRF only CHOOSES the candidates (the best topK x 2). The score people see is the cosine (score.py): an RRF value is not
a relevance and cannot be compared with a floor.
"""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Channel:
    name: str  # "vector", "lexical"
    weight: float
    ranked_ids: Sequence[str]  # best first, no duplicates


@dataclass(frozen=True, slots=True)
class Fused:
    chunk_id: str
    rrf: float
    ranks: dict[str, int]  # channel name -> rank (from 1) in that channel, only the channels that found it


def rrf(channels: Sequence[Channel], k: int = 60) -> list[Fused]:
    """Every chunk of every channel, best fused value first; ties broken by chunk id so the order is always the same."""
    if k < 1:
        raise ValueError("k must be at least 1")
    total: dict[str, float] = {}
    ranks: dict[str, dict[str, int]] = {}
    for ch in channels:
        if ch.weight < 0:
            raise ValueError(f"channel {ch.name}: a weight cannot be negative")
        seen: set[str] = set()
        for position, chunk_id in enumerate(ch.ranked_ids, start=1):
            if chunk_id in seen:
                raise ValueError(f"channel {ch.name}: chunk {chunk_id} appears twice")
            seen.add(chunk_id)
            total[chunk_id] = total.get(chunk_id, 0.0) + ch.weight / (k + position)
            ranks.setdefault(chunk_id, {})[ch.name] = position
    order = sorted(total, key=lambda cid: (-total[cid], cid))
    return [Fused(cid, total[cid], ranks[cid]) for cid in order]
