"""Hybrid retrieval: dense (vector) and lexical channels, fused with weighted reciprocal rank fusion.

Only chunks in the requested datasets of the caller's own tenant schema can be returned.
"""

import re
from dataclasses import dataclass
from uuid import UUID

from eurus_ai.chassis.db import get_db
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.chassis.tenant_schema import ensure_tenant_tables
from eurus_ai.modules import gateway

CANDIDATES = 30  # per channel
RRF_K = 60
WEIGHTS = {"dense": 1.0, "lexical": 1.0}
_TERM = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: str
    document_id: str
    dataset_id: str
    title: str
    content: str
    heading: str
    page_from: int | None
    page_to: int | None
    score: float


_COLUMNS = "c.chunk_id, c.document_id, c.dataset_id, c.title, c.content, c.heading, c.page_from, c.page_to"


def _to_chunk(row: dict, score: float) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=str(row["chunk_id"]),
        document_id=str(row["document_id"]),
        dataset_id=str(row["dataset_id"]),
        title=row["title"],
        content=row["content"],
        heading=row["heading"],
        page_from=row["page_from"],
        page_to=row["page_to"],
        score=score,
    )


def _or_query(query: str) -> str | None:
    """'how many leave days' -> 'how | many | leave | days'. Plain OR so a natural question still matches."""
    terms = list(dict.fromkeys(t for t in _TERM.findall(query.lower()) if len(t) > 1))
    return " | ".join(terms) or None


def fuse(rankings: dict[str, list[str]], weights: dict[str, float] = WEIGHTS, k: int = RRF_K) -> dict[str, float]:
    """Weighted reciprocal rank fusion: score(d) = sum over channels of weight / (k + rank)."""
    scores: dict[str, float] = {}
    for channel, ids in rankings.items():
        for rank, chunk_id in enumerate(ids, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + weights.get(channel, 1.0) / (k + rank)
    return scores


async def retrieve(
    ctx: TenantContext, query: str, dataset_ids: list[UUID | str], top_k: int = 8
) -> list[RetrievedChunk]:
    if not dataset_ids or not query.strip():
        return []
    db = get_db()
    await ensure_tenant_tables(db, ctx)
    embedded = await gateway.embed(gateway.ModelClass.EMBED_DEFAULT, [query])
    vector = "[" + ",".join(f"{x:.6f}" for x in embedded.vectors[0]) + "]"
    datasets = [str(d) for d in dataset_ids]

    async with db.tenant_tx(ctx) as conn:
        cur = await conn.execute(
            f"""SELECT {_COLUMNS} FROM chunks c JOIN chunk_embeddings e USING (chunk_id)
                 WHERE c.dataset_id = ANY(%s::uuid[]) AND e.embedding_model = %s
                   AND vector_dims(e.embedding) = %s
                 ORDER BY e.embedding <=> %s::vector LIMIT %s""",
            (datasets, embedded.model, embedded.dimensions, vector, CANDIDATES),
        )
        dense = await cur.fetchall()
        lexical: list[dict] = []
        if tsquery := _or_query(query):
            cur = await conn.execute(
                f"""SELECT {_COLUMNS} FROM chunks c, to_tsquery('simple', %s) q
                     WHERE c.dataset_id = ANY(%s::uuid[]) AND c.tsv @@ q
                     ORDER BY ts_rank_cd(c.tsv, q) DESC LIMIT %s""",
                (tsquery, datasets, CANDIDATES),
            )
            lexical = await cur.fetchall()

    rows = {str(r["chunk_id"]): r for r in [*dense, *lexical]}
    scores = fuse(
        {"dense": [str(r["chunk_id"]) for r in dense], "lexical": [str(r["chunk_id"]) for r in lexical]},
    )
    ranked = sorted(scores, key=lambda cid: (-scores[cid], cid))[:top_k]
    return [_to_chunk(rows[cid], scores[cid]) for cid in ranked]
