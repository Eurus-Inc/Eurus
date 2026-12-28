"""Which datasets are searched, and in which embedding space (step 8 design, section 9).

    searched = requested ∩ allowed(caller)        allowed can only NARROW what was requested, never widen it
    each searched dataset gets an availability from ingestion's view v_retrieval_datasets_v1
    groups   = the searchable datasets, grouped by embedding space (one gateway call and one statement per group)

The tenant is never part of the scope: it is the schema the transaction is pinned to (rule R1). If the scope cannot be
read, the search fails; there is no default scope to fall back to (rule R14).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from eurus_ai.chassis.db import Conn
from eurus_ai.chassis.tenant import TenantContext

from .types import Availability


class ScopePolicy(Protocol):
    """Who may search which datasets. The seam for later steps: an assistant's bound datasets (step 13), the caller's
    dataset grants and document permissions (step 20). It returns a SUBSET of what was requested."""

    def allowed(self, ctx: TenantContext, requested: Sequence[str]) -> tuple[str, ...]: ...


class DatasetManagersPolicy:
    """Step 8: the search route is open only to OrgAdmin, Admin, DatasetAdmin and Builder (D-8c), who may already see
    every dataset of their tenant, and the orchestrator passes its own datasets. So the request is kept as it is."""

    def allowed(self, ctx: TenantContext, requested: Sequence[str]) -> tuple[str, ...]:
        return tuple(requested)


@dataclass(frozen=True, slots=True)
class Group:
    """The searchable datasets of one embedding space."""

    embedding_space_id: str
    compatibility_key: str  # the gateway's vector_space_id, e.g. "local/hash-bow@1536"
    model_class: str
    dims: int
    min_similarity: float  # recall floor (applied to the dense channel, in SQL)
    min_relevance: float | None  # this space's default precision floor (None: the platform setting)
    ann_ready: bool  # the space's HNSW index is valid
    dataset_ids: tuple[str, ...]
    visible_chunks: int


@dataclass(frozen=True, slots=True)
class Scope:
    availability: dict[str, Availability]  # every requested dataset id
    groups: tuple[Group, ...]


async def resolve(tx: Conn, requested: Sequence[str], allowed: Sequence[str]) -> Scope:
    """Reads the dataset view once for the allowed datasets. A requested dataset that is not allowed, or has no row (no
    document ever indexed, or not this tenant's), is `empty`: searched by nobody, hidden from nobody."""
    allowed_set = set(allowed)
    rows = []
    if allowed:
        rows = await (
            await tx.execute(
                """SELECT dataset_id::text AS dataset_id, embedding_space_id::text AS embedding_space_id,
                          compatibility_key, model_class, dims, min_similarity, min_relevance, ann_ready,
                          visible_documents, visible_chunks, indexing_documents
                     FROM v_retrieval_datasets_v1
                    WHERE dataset_id = ANY (%s::uuid[])""",
                (list(allowed),),
            )
        ).fetchall()
    availability = {d: Availability.EMPTY for d in requested}
    spaces: dict[str, dict] = {}
    for r in rows:
        if r["dataset_id"] not in allowed_set:
            continue  # cannot happen (the filter), but scope is never widened by what the database returns
        if r["visible_documents"] > 0:
            availability[r["dataset_id"]] = (
                Availability.PARTIALLY_READY if r["indexing_documents"] > 0 else Availability.READY
            )
            g = spaces.setdefault(r["embedding_space_id"], {"row": r, "datasets": [], "chunks": 0})
            g["datasets"].append(r["dataset_id"])
            g["chunks"] += r["visible_chunks"]
        elif r["indexing_documents"] > 0:
            availability[r["dataset_id"]] = Availability.INDEXING
    groups = tuple(
        Group(
            embedding_space_id=space_id,
            compatibility_key=g["row"]["compatibility_key"],
            model_class=g["row"]["model_class"],
            dims=int(g["row"]["dims"]),
            min_similarity=float(g["row"]["min_similarity"]),
            min_relevance=None if g["row"]["min_relevance"] is None else float(g["row"]["min_relevance"]),
            ann_ready=bool(g["row"]["ann_ready"]),
            dataset_ids=tuple(sorted(g["datasets"])),
            visible_chunks=int(g["chunks"]),
        )
        for space_id, g in sorted(spaces.items())
    )
    return Scope(availability, groups)
