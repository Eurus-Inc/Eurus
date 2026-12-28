"""HTTP routes of the retrieval module: POST /api/v1/search (step 8 design, section 14.1; MBD §21.14.7, D-8t).

For OrgAdmin, Admin, DatasetAdmin and Builder (action `search.query`, D-8c): testing what a dataset finds. End users
search through an assistant (step 13). Every limit is checked before any work; the codes are the MBD's:
  - the query: 1-4,000 characters of text                          EUR-RET-4221
  - a strategy other than hybrid or semantic, or `rerank: true`    EUR-RET-4222
  - a filter other than documentIds, or more than 100 ids          EUR-RET-4223
  - everything else (unknown fields, topK, ids, types)             EUR-API-0400
The route only translates JSON to a RetrieveRequest and the RetrieveResult back; the search itself is service.py.
`/internal/v1/retrieve` stays declared but is not built: the orchestrator calls retrieve() in the same process (D-8d).
"""

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from eurus_ai.chassis.auth import AuthContext, require, tenant_of
from eurus_ai.chassis.logging import current_request_id

from . import errors
from .lexical import query_words
from .service import MAX_DOCUMENT_IDS, retrieve
from .snippet import snippet
from .types import QueryText, RetrievedChunk, RetrieveRequest, RetrieveResult

router = APIRouter(tags=["retrieval"])


class Include(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: bool = False
    diagnostics: bool = False


class SearchBody(BaseModel):
    """The request. Fields with their own MBD code are loosely typed here and checked by hand below, so a wrong value
    gets that code rather than the generic 400. Unknown fields are refused: a caller never sets internals."""

    model_config = ConfigDict(extra="forbid")
    query: Any
    dataset_ids: Annotated[list[UUID], Field(alias="datasetIds", min_length=1, max_length=20)]
    strategy: Any = "hybrid"
    # None: EURUS_RETRIEVAL_TOP_K (8).
    top_k: Annotated[int | None, Field(alias="topK", ge=1, le=32, strict=True)] = None
    min_relevance: Annotated[float | None, Field(alias="minRelevance", ge=0, le=1)] = None
    rerank: Annotated[bool | None, Field(strict=True)] = None
    filters: Any = None
    include: Include = Field(default_factory=Include)


def _document_filter(filters: Any) -> tuple[str, ...] | None:
    if filters is None:
        return None
    if not isinstance(filters, dict) or set(filters) - {"documentIds"}:
        raise errors.filter_invalid("The only filter is documentIds")
    ids = filters.get("documentIds")
    if ids is None:
        return None
    if not isinstance(ids, list) or len(ids) > MAX_DOCUMENT_IDS:
        raise errors.filter_invalid(f"documentIds must be a list of at most {MAX_DOCUMENT_IDS} ids")
    try:
        # An empty list is kept as it is: retrieve() refuses it (an empty filter never means "every document").
        return tuple(str(UUID(str(i))) for i in ids)
    except ValueError:
        raise errors.filter_invalid("documentIds must be UUIDs") from None


def _result(c: RetrievedChunk, words: list[str], include: Include) -> dict:
    out: dict = {
        "rank": c.rank,
        "chunkId": c.chunk_id,
        "documentId": c.document_id,
        "datasetId": c.dataset_id,
        "documentVersion": c.content_version,
        "title": c.title,
        "heading": c.heading,
        "sectionPath": list(c.section_path),
        "pages": {"from": c.page_from, "to": c.page_to} if c.page_from is not None else None,
        "kind": c.kind,
        "score": round(c.score, 6),
        "channels": list(c.channels),
        "snippet": snippet(c.text, words),
    }
    if include.text:
        out["text"] = c.text
    if include.diagnostics:
        out["scores"] = {
            "similarity": c.scores.similarity,
            "denseRank": c.scores.dense_rank,
            "lexicalRank": c.scores.lexical_rank,
            "lexRank": c.scores.lex_rank,
            "rrf": c.scores.rrf,
        }
    return out


def _body(result: RetrieveResult, question: str, include: Include) -> dict:
    words = query_words(question)
    body = {
        "queryId": result.query_id,
        "strategy": result.strategy,
        "latencyMs": result.latency_ms,
        "reranked": result.reranked,
        "results": [_result(c, words, include) for c in result.contexts],
        "noContextReason": result.no_context_reason.value if result.no_context_reason else None,
        "datasetAvailability": {k: v.value for k, v in result.dataset_availability.items()},
        "degraded": list(result.degraded),
        "page": {"nextCursor": None, "limit": result.top_k},
    }
    if include.diagnostics:
        body["diagnostics"] = result.diagnostics
    return body


@router.post("/api/v1/search")
async def search(
    request: Request,
    body: SearchBody,
    auth: Annotated[AuthContext, Depends(require("search.query"))],
) -> dict:
    if not isinstance(body.query, str):
        raise errors.query_invalid("The query must be text")
    if body.strategy not in ("hybrid", "semantic"):
        raise errors.option_unavailable("The strategy must be hybrid or semantic (graph and custom are not available)")
    if body.rerank:
        raise errors.option_unavailable("Reranking is not available yet")
    documents = _document_filter(body.filters)
    result = await retrieve(
        tenant_of(auth),
        RetrieveRequest(
            dataset_ids=tuple(str(d) for d in body.dataset_ids),
            query=QueryText(body.query),
            mode=body.strategy,
            top_k=body.top_k,
            min_relevance=body.min_relevance,
            document_ids=documents,
            origin="search",
        ),
        actor_sub=auth.user_id,
        request_id=current_request_id(),
    )
    return _body(result, body.query, body.include)
