"""From candidates to the final list: pool, score, floor, soft cap, order (step 8 design, sections 12.2-12.4).

A pure function, so the rules easiest to get subtly wrong are tested with plain values:
  1. POOL: the best `topK x pool_factor` candidates by RRF (fusion chose them, fuse.py).
  2. SCORE: the cosine similarity to the question, clamped to [0, 1] (MBD ADR-237). A candidate with no vector in its
     space (it should not exist) is dropped and counted.
  3. FLOOR: anything under its floor is dropped. Each candidate carries its own space's floor, because cosine values
     differ by model; a floor in the request applies to all. All dropped: `below_threshold`.
  4. SOFT CAP: walking the survivors best score first, a document gets at most `max_per_document` chunks; the held-back
     ones fill any slots left, so nothing above the floor is lost when there are few documents, and one long document
     cannot take every slot when there are many.
  5. ORDER: score high to low, then RRF, then chunk id; ranks 1..n. The scores a person sees always fall down the list.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from .types import NoContextReason


@dataclass(frozen=True, slots=True)
class Candidate:
    chunk_id: str
    document_id: str
    similarity: float | None  # cosine to the question in the chunk's own space; None if the chunk has no vector there
    rrf: float
    floor: float  # the min_relevance that applies to this candidate


@dataclass(frozen=True, slots=True)
class Scored:
    candidate: Candidate
    score: float


@dataclass(frozen=True, slots=True)
class Outcome:
    chosen: tuple[Scored, ...]  # final order
    reason: NoContextReason | None
    pool: int  # candidates kept for scoring
    below_threshold: int
    held_back_by_cap: int  # chunks the cap held back that did not get a slot
    missing_vector: int


def clamp_score(similarity: float) -> float:
    """Cosine in [-1, 1] -> score in [0, 1]. A NaN (a broken vector) becomes 0, which no floor above 0 lets through."""
    if math.isnan(similarity):
        return 0.0
    return min(1.0, max(0.0, similarity))


def _order_key(s: Scored) -> tuple[float, float, str]:
    return (-s.score, -s.candidate.rrf, s.candidate.chunk_id)


def choose(
    candidates: Sequence[Candidate],
    *,
    top_k: int,
    pool_factor: int = 2,
    max_per_document: int = 4,
) -> Outcome:
    if top_k < 1 or pool_factor < 1 or max_per_document < 1:
        raise ValueError("top_k, pool_factor and max_per_document must be at least 1")
    if not candidates:
        return Outcome((), NoContextReason.NO_CANDIDATES, 0, 0, 0, 0)

    by_rrf = sorted(candidates, key=lambda c: (-c.rrf, c.chunk_id))
    pool = by_rrf[: top_k * pool_factor]

    missing = 0
    passed: list[Scored] = []
    below = 0
    for c in pool:
        if c.similarity is None:
            missing += 1
            continue
        s = Scored(c, clamp_score(c.similarity))
        if s.score < c.floor:
            below += 1
            continue
        passed.append(s)
    if not passed:
        reason = NoContextReason.BELOW_THRESHOLD if below else NoContextReason.NO_CANDIDATES
        return Outcome((), reason, len(pool), below, 0, missing)

    passed.sort(key=_order_key)
    taken: list[Scored] = []
    held: list[Scored] = []
    per_document: dict[str, int] = {}
    for s in passed:
        if len(taken) == top_k:
            break
        n = per_document.get(s.candidate.document_id, 0)
        if n >= max_per_document:
            held.append(s)
            continue
        per_document[s.candidate.document_id] = n + 1
        taken.append(s)
    refill = held[: top_k - len(taken)]
    taken.extend(refill)
    taken.sort(key=_order_key)
    return Outcome(tuple(taken), None, len(pool), below, len(held) - len(refill), missing)
