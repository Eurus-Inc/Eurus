"""One search, in order (step 8 design, section 7.2). The steps live in their own files; this one only runs them.

    1. check the request                        (limits, here; the route checks them first too)
    2. which datasets, in which spaces          scope.py, one read of ingestion's dataset view
    3. the question as a vector, per space      query_embed.py, one gateway call per space
    4. meaning + word search, per space         statement.py, ONE statement per space
    5. merge the channels                       fuse.py (RRF)
    6. pool, score, floor, cap, order           score.py
    7. second defence, build the result         here
    8. one query log row                        querylog.py, in the background (never fails or slows the search)

Everything runs under one deadline (deadline.py). An empty answer always says why (rule R6); a failure is always an
error code, never an empty answer: 503 EUR-RET-0503 when no space could embed the question, 504 EUR-RET-5041 when time
ran out, 500 EUR-API-0500 when a row outside the scope appears (a bug, rule R2's second defence).

`neighbours()` is the second door, for step 9's context assembly: the chunks just before and after given chunks.
"""

import logging
import math
import time
import uuid
from collections.abc import Sequence

import psycopg.errors
from psycopg_pool import PoolTimeout

from eurus_ai.chassis.errors import UNEXPECTED_CODE, Problem, as_problem
from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.tenant import TenantContext

from . import errors, fuse, querylog, runtime, score, statement
from .deadline import Deadline
from .lexical import normalise_query, relaxed_query, strict_query
from .query_embed import DeadlineReached, Unavailable, embed_question, to_halfvec_text
from .scope import Group, resolve
from .types import (
    Availability,
    ChunkScores,
    NeighbourChunk,
    NeighbourRef,
    Neighbours,
    NoContextReason,
    RetrievedChunk,
    RetrieveRequest,
    RetrieveResult,
)

log = logging.getLogger("eurus_ai.retrieval")

MAX_DATASETS = 20
MAX_DOCUMENT_IDS = 100
MAX_TOP_K = 32
MAX_NEIGHBOUR_REFS = 2 * MAX_TOP_K  # step 9 asks for the neighbours of the sources it placed, at most a few dozen
ORIGINS = ("search", "chat", "eval")
# Time kept back, after the statement, to build and send the answer: an invariant of how the deadline is shared, not
# a tuning knob. It also absorbs the rounding of the clock, so "the wait ended at the deadline" is recognised.
ANSWER_MARGIN_MS = 50
# Retry-After when the gateway said "try later" without a delay of its own.
DEFAULT_RETRY_AFTER_S = 5
CHANNEL_WEIGHTS = {"vector": 1.0, "lexical": 1.0}  # MBD ADR-235


def _uuid_list(values: Sequence[str]) -> list[str]:
    """Canonical lower-case UUID strings, duplicates removed in order. Raises ValueError on anything else."""
    out: dict[str, None] = {}
    for v in values:
        out.setdefault(str(uuid.UUID(str(v))), None)
    return list(out)


def _bad_request(detail: str) -> Problem:
    return Problem(400, "EUR-API-0400", detail)


def _text_of(req: RetrieveRequest) -> str | None:
    q = getattr(req.query, "standalone_question", None) if req.query is not None else None
    return q if isinstance(q, str) else None


def _checked(req: RetrieveRequest, top_k_default: int) -> tuple[str, list[str], list[str] | None, int]:
    """Every limit, before any work (the in-process door gets the same checks as the route)."""
    text = _text_of(req)
    question = normalise_query(text) if text is not None else None
    if question is None:
        raise errors.query_invalid("The query must be 1 to 4,000 characters of text")
    try:
        datasets = _uuid_list(req.dataset_ids)
    except (ValueError, TypeError):
        raise _bad_request("datasetIds must be UUIDs") from None
    if not 1 <= len(datasets) <= MAX_DATASETS:
        raise _bad_request(f"Name 1 to {MAX_DATASETS} datasets (an empty list never means all)")
    if req.mode not in ("hybrid", "semantic"):
        raise errors.option_unavailable(f"Strategy {req.mode!r} is not available")
    top_k = top_k_default if req.top_k is None else req.top_k
    if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= MAX_TOP_K:
        raise _bad_request(f"topK must be 1 to {MAX_TOP_K}")
    if req.min_relevance is not None and not 0.0 <= req.min_relevance <= 1.0:
        raise _bad_request("minRelevance must be 0 to 1")
    if req.origin not in ORIGINS:
        raise _bad_request("origin must be search, chat or eval")
    if req.turn_id is not None:
        try:
            uuid.UUID(str(req.turn_id))
        except ValueError:
            raise _bad_request("turnId must be a UUID") from None
    documents = None
    if req.document_ids is not None:
        # An empty list never means "every document": that would turn "you may see none of them" into "all of them".
        if not req.document_ids:
            raise errors.filter_invalid("documentIds must name at least one document (leave it out to search all)")
        try:
            documents = _uuid_list(req.document_ids)
        except (ValueError, TypeError):
            raise errors.filter_invalid("documentIds must be UUIDs") from None
        if len(documents) > MAX_DOCUMENT_IDS:
            raise errors.filter_invalid(f"At most {MAX_DOCUMENT_IDS} documentIds")
    return question, datasets, documents, top_k


def _time_problem(err: BaseException, deadline: Deadline) -> Problem | None:
    """A database wait that ran into the deadline is EUR-RET-5041; anything else is left to the chassis."""
    if isinstance(err, psycopg.errors.QueryCanceled):
        return errors.deadline_exceeded()  # our statement_timeout: the deadline, or the statement's own cap
    if isinstance(err, PoolTimeout) and deadline.left_ms() < ANSWER_MARGIN_MS:
        return errors.deadline_exceeded()  # the pool wait was bounded by the time left
    return None


class _Search:
    """The state of one search, so the query log can be written whatever way the search ends."""

    def __init__(self, ctx: TenantContext, req: RetrieveRequest, actor_sub: str | None) -> None:
        self.ctx = ctx
        self.req = req
        self.actor_sub = actor_sub
        self.started = time.monotonic()
        self.query_id = uuid7()
        self.question = ""
        self.datasets: list[str] = []
        self.top_k = 0
        self.min_relevance: float | None = None
        self.degraded: list[str] = []
        self.diagnostics: dict = {"groups": [], "reranked": False}

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def log(self, result: RetrieveResult | None, error_code: str | None) -> None:
        """One log line now; the query log row in the background (it never delays the answer)."""
        rt = runtime.current()
        total = self.elapsed_ms()
        reason = result.no_context_reason.value if result and result.no_context_reason else None
        log.info(
            "search finished",
            extra={
                "fields": {
                    "query_id": self.query_id,
                    "search_mode": self.req.mode,
                    "search_form": ",".join(g["form"] for g in self.diagnostics["groups"]) or None,
                    "result_count": len(result.contexts) if result else 0,
                    "no_context_reason": reason,
                    "latency_ms": total,
                    "error_code": error_code,
                }
            },
        )
        if not self.datasets:
            return  # the request was refused before it named anything to search: nothing worth keeping
        querylog.submit(
            rt.chassis.db,
            self.ctx,
            querylog.QueryLogRow(
                query_id=self.query_id,
                origin=self.req.origin,
                actor_sub=self.actor_sub,
                turn_id=self.req.turn_id,
                query_text=self.question,
                dataset_ids=self.datasets,
                mode=self.req.mode,
                top_k=self.top_k,
                min_relevance=self.min_relevance,
                result_count=len(result.contexts) if result else 0,
                no_context_reason=reason,
                error_code=error_code,
                result_chunk_ids=[c.chunk_id for c in result.contexts] if result else [],
                result_scores=[c.score for c in result.contexts] if result else [],
                degraded=self.degraded,
                diagnostics=self.diagnostics,
                total_ms=total,
            ),
            rt.settings.query_log_write_timeout_ms,
        )


async def retrieve(
    ctx: TenantContext, req: RetrieveRequest, *, actor_sub: str | None = None, request_id: str | None = None
) -> RetrieveResult:
    """The chunks of `req.dataset_ids` that best answer the question, best first, each with a score in [0, 1].

    Raises Problem: 400 EUR-API-0400 or 422 EUR-RET-4221-4223 for a bad request, 503 EUR-RET-0503 when no space could
    embed the question, 504 EUR-RET-5041 when the deadline ran out, 500 when the second defence trips. A database
    failure is raised as it is (the chassis answers 503 or 500). Every way out is logged. The tenant is `ctx`, taken
    from the token by the caller; nothing in `req` can choose it.
    """
    search = _Search(ctx, req, actor_sub)
    try:
        result = await _run(search, request_id)
    except Problem as p:
        search.log(None, p.code)
        raise
    except Exception as err:  # noqa: BLE001 - logged, then raised unchanged (cancellation is not an Exception)
        known = as_problem(err)
        search.log(None, known.code if known else UNEXPECTED_CODE)
        raise
    search.log(result, None)
    return result


async def _run(search: _Search, request_id: str | None) -> RetrieveResult:
    rt = runtime.current()
    s = rt.settings
    db = rt.chassis.db
    ctx, req = search.ctx, search.req
    deadline = Deadline.after_ms(s.timeout_ms).earliest(req.deadline)
    question, datasets, documents, top_k = _checked(req, s.top_k)
    search.question, search.datasets, search.top_k = question, datasets, top_k

    # 2. Scope: requested ∩ allowed, then availability and the embedding spaces, in one read.
    requested = set(datasets)
    allowed = tuple(d for d in rt.policy.allowed(ctx, datasets) if d in requested)  # a policy only narrows (R2)
    try:
        async with db.tenant_tx(ctx, timeout_s=deadline.left_s()) as tx:
            await tx.execute(
                "SELECT set_config('statement_timeout', %s, true)", (f"{deadline.cap_ms(s.scope_timeout_ms)}ms",)
            )
            scope = await resolve(tx, datasets, allowed)
    except (psycopg.Error, PoolTimeout) as err:
        problem = _time_problem(err, deadline)
        if problem is None:
            raise
        raise problem from err
    availability = dict(scope.availability)

    if not scope.groups:
        return _empty(search, NoContextReason.NO_READY_DOCUMENTS, availability, req.mode, top_k)

    # 3. The question as a vector, once per embedding space. A space that cannot embed it is skipped and reported.
    embedded: list[tuple[Group, list[float], dict]] = []
    retry_after: list[int] = []
    any_retryable = False
    for g in scope.groups:
        if deadline.expired():
            raise errors.deadline_exceeded()
        t0 = time.monotonic()
        try:
            vector = await embed_question(
                ctx,
                g,
                question,
                deadline=deadline,
                cap_ms=s.embed_timeout_ms,
                request_id=request_id,
                turn_id=req.turn_id,
            )
        except DeadlineReached:
            raise errors.deadline_exceeded() from None
        except Unavailable as u:
            for d in g.dataset_ids:
                availability[d] = Availability.EMBEDDING_UNAVAILABLE
            search.degraded.append(f"space_unavailable:{g.embedding_space_id}")
            any_retryable = any_retryable or u.retryable
            if u.retry_after_seconds:
                retry_after.append(u.retry_after_seconds)
            continue
        diag = {
            "embeddingSpaceId": g.embedding_space_id,
            "datasets": len(g.dataset_ids),
            "visibleChunks": g.visible_chunks,
            "embedMs": int((time.monotonic() - t0) * 1000),
            "form": statement.choose_form(g, exact_max_chunks=s.exact_max_chunks, has_document_filter=bool(documents)),
        }
        search.diagnostics["groups"].append(diag)
        embedded.append((g, vector, diag))
    if not embedded:
        fallback = DEFAULT_RETRY_AFTER_S if any_retryable else None
        raise errors.nothing_embeddable(max(retry_after) if retry_after else fallback)

    # 4 and 5. One statement per space, then RRF over the two channels of that space.
    strict = strict_query(question) if req.mode == "hybrid" else None
    relaxed = relaxed_query(question) if req.mode == "hybrid" else None
    candidates: list[score.Candidate] = []
    rows_by_id: dict[str, dict] = {}
    searched = {d for g, _, _ in embedded for d in g.dataset_ids}
    floors: dict[str, float] = {}
    for g, vector, diag in embedded:
        found, stats = await _statement(
            ctx,
            g,
            diag,
            deadline,
            vector_text=to_halfvec_text(vector),
            strict=strict,
            relaxed=relaxed,
            documents=documents,
            mode=req.mode,
        )
        # The index search may stop early on a dataset that is a small part of a big space (it reads at most
        # EURUS_RETRIEVAL_HNSW_MAX_SCAN_TUPLES rows). When it found fewer chunks than it should have, the same search
        # runs again in the exact form, which always finds them (bounded by the same deadline).
        if diag["form"] == "ann" and stats["n_visible"] < min(s.candidates_per_channel, g.visible_chunks):
            diag["annFallback"] = stats["n_visible"]
            diag["form"] = "exact"
            found, stats = await _statement(
                ctx,
                g,
                diag,
                deadline,
                vector_text=to_halfvec_text(vector),
                strict=strict,
                relaxed=relaxed,
                documents=documents,
                mode=req.mode,
            )
        # The space's own floor; a request's floor replaces it. (The platform setting is the last resort for a space
        # without one: the column is NOT NULL today, but the floor must never silently become 0.)
        floor = req.min_relevance
        if floor is None:
            floor = g.min_relevance if g.min_relevance is not None else s.min_relevance
        floors[g.embedding_space_id] = floor
        diag["minRelevance"] = floor
        channels = [
            fuse.Channel(
                "vector",
                CHANNEL_WEIGHTS["vector"],
                [r["chunk_id"] for r in sorted(found, key=lambda r: r["dense_rank"] or 0) if r["dense_rank"]],
            ),
            fuse.Channel(
                "lexical",
                CHANNEL_WEIGHTS["lexical"],
                [r["chunk_id"] for r in sorted(found, key=lambda r: r["lexical_rank"] or 0) if r["lexical_rank"]],
            ),
        ]
        fused = {f.chunk_id: f for f in fuse.rrf(channels, k=s.rrf_k)}
        for r in found:
            _second_defence(r, searched, documents, search.query_id)
            similarity = None if r["similarity"] is None else float(r["similarity"])
            if similarity is not None and math.isnan(similarity):
                similarity = 0.0  # a stored zero vector (it should never exist): no relevance, and valid JSON
            rows_by_id[r["chunk_id"]] = {**r, "similarity": similarity, "_fused": fused[r["chunk_id"]]}
            candidates.append(
                score.Candidate(
                    chunk_id=r["chunk_id"],
                    document_id=r["document_id"],
                    similarity=similarity,
                    rrf=fused[r["chunk_id"]].rrf,
                    floor=floor,
                )
            )

    # 6. Pool, score, floor, soft cap, order. With one space (the usual case) the floor used is that space's; with
    # several, each candidate was judged by its own space's floor and the lowest is reported (each is in diagnostics).
    search.min_relevance = req.min_relevance if req.min_relevance is not None else min(floors.values())
    outcome = score.choose(candidates, top_k=top_k, pool_factor=s.pool_factor, max_per_document=s.max_per_document)
    contexts = tuple(_chunk(rank, sc, rows_by_id[sc.candidate.chunk_id]) for rank, sc in enumerate(outcome.chosen, 1))
    search.diagnostics.update(
        pool=outcome.pool,
        scored=len(candidates),
        belowThreshold=outcome.below_threshold,
        heldBackByCap=outcome.held_back_by_cap,
        missingVector=outcome.missing_vector,
        minRelevance=search.min_relevance,
        minRelevanceSource="request" if req.min_relevance is not None else "space",
        relaxedQuery=relaxed is not None,
        totalMs=search.elapsed_ms(),
    )
    return RetrieveResult(
        query_id=search.query_id,
        strategy=req.mode,
        contexts=contexts,
        no_context_reason=outcome.reason,
        dataset_availability=availability,
        degraded=tuple(search.degraded),
        min_relevance=search.min_relevance,
        latency_ms=search.elapsed_ms(),
        top_k=top_k,
        diagnostics=search.diagnostics,
    )


async def _statement(
    ctx: TenantContext,
    g: Group,
    diag: dict,
    deadline: Deadline,
    *,
    vector_text: str,
    strict: str | None,
    relaxed: str | None,
    documents: list[str] | None,
    mode: str,
) -> tuple[list[dict], dict]:
    """Runs the space's one statement in the form `diag["form"]`; returns the candidate rows and the stats row."""
    rt = runtime.current()
    s = rt.settings
    if deadline.expired():
        raise errors.deadline_exceeded()
    plan = statement.build(
        g,
        vector_text=vector_text,
        question=strict,
        relaxed=relaxed,
        document_ids=documents,
        mode=mode,
        k=s.candidates_per_channel,
        relax_below=s.lexical_relax_below,
        form=diag["form"],
    )
    t0 = time.monotonic()
    try:
        async with rt.chassis.db.tenant_tx(ctx, timeout_s=deadline.left_s()) as tx:
            await statement.set_limits(
                tx,
                statement_timeout_ms=deadline.cap_ms(s.statement_timeout_ms, ANSWER_MARGIN_MS),
                ef_search=s.hnsw_ef_search,
                iterative_scan=s.hnsw_iterative_scan,
                max_scan_tuples=s.hnsw_max_scan_tuples,
            )
            rows = await statement.run(tx, plan)
    except (psycopg.Error, PoolTimeout) as err:
        problem = _time_problem(err, deadline)
        if problem is None:
            raise
        raise problem from err
    stats = rows[0]
    found = [r for r in rows if r["chunk_id"] is not None]
    diag.update(
        statementMs=diag.get("statementMs", 0) + int((time.monotonic() - t0) * 1000),
        dense={
            "n": sum(1 for r in found if r["dense_rank"] is not None),
            "raw": stats["n_raw"],
            "droppedInvisible": stats["n_raw"] - stats["n_visible"],
            "belowRecallFloor": stats["n_visible"] - stats["n_above_floor"],
        },
        lexical={
            "n": sum(1 for r in found if r["lexical_rank"] is not None),
            "strict": stats["n_strict"],
            "relaxed": stats["n_relaxed"],
        },
    )
    return found, stats


def _second_defence(row: dict, searched: set[str], documents: list[str] | None, query_id: str) -> None:
    """Every row is checked again before it leaves the module: in a searched dataset, and in the named documents.
    A row that is not is a bug somewhere above (a filter left out), so the search fails rather than return a list that
    may hold another dataset's text (rule R2)."""
    if row["dataset_id"] in searched and (documents is None or row["document_id"] in documents):
        return
    log.error(
        "a search returned a row outside its scope",
        extra={"fields": {"query_id": query_id, "dataset_id": row["dataset_id"], "document_id": row["document_id"]}},
    )
    raise Problem(500, "EUR-API-0500", "The search failed")


def _empty(search: _Search, reason: NoContextReason, availability: dict, mode: str, top_k: int) -> RetrieveResult:
    search.diagnostics["totalMs"] = search.elapsed_ms()
    return RetrieveResult(
        query_id=search.query_id,
        strategy=mode,  # type: ignore[arg-type]
        contexts=(),
        no_context_reason=reason,
        dataset_availability=availability,
        degraded=tuple(search.degraded),
        min_relevance=None,
        latency_ms=search.elapsed_ms(),
        top_k=top_k,
        diagnostics=search.diagnostics,
    )


def _chunk(rank: int, sc: score.Scored, r: dict) -> RetrievedChunk:
    f: fuse.Fused = r["_fused"]
    return RetrievedChunk(
        rank=rank,
        chunk_id=r["chunk_id"],
        document_id=r["document_id"],
        dataset_id=r["dataset_id"],
        index_version=r["index_version"],
        content_version=r["content_version"],
        title=r["title"],
        heading=r["heading"],
        section_path=tuple(r["section_path"] or ()),
        section_id=r["section_id"],
        seq=r["seq"],
        page_from=r["page_from"],
        page_to=r["page_to"],
        page_offsets=tuple(r["page_offsets"]) if r["page_offsets"] is not None else None,
        kind=r["kind"],
        text=r["content"],
        overlap_chars=r["overlap_chars"],
        score=sc.score,
        scores=ChunkScores(
            similarity=float(r["similarity"]),
            dense_rank=r["dense_rank"],
            lexical_rank=r["lexical_rank"],
            lex_rank=None if r["lex"] is None else float(r["lex"]),
            rrf=f.rrf,
        ),
        channels=tuple(c for c in ("vector", "lexical") if c in f.ranks),
    )


# ------------------------------------------------------------------------------------------------- neighbours


async def neighbours(
    ctx: TenantContext,
    refs: Sequence[NeighbourRef],
    *,
    dataset_ids: Sequence[str],
    deadline: Deadline | None = None,
) -> dict[str, Neighbours]:
    """For each ref (by chunk id): the visible chunk just before and just after it in the same document VERSION and the
    same section, inside `dataset_ids` (step 9 merges and expands sources with them; N1).

    A ref of a version that is no longer active has no neighbours (the dataset was re-indexed in between): the caller
    then simply does not expand. Same scope rules as retrieve(): the datasets go through the scope policy, every row is
    checked again, and the tenant is `ctx`. At most 20 datasets and 64 refs.
    """
    rt = runtime.current()
    s = rt.settings
    deadline = Deadline.after_ms(s.timeout_ms).earliest(deadline)
    try:
        datasets = _uuid_list(dataset_ids)
        refs = [
            NeighbourRef(
                str(uuid.UUID(r.chunk_id)),
                str(uuid.UUID(r.dataset_id)),
                str(uuid.UUID(r.document_id)),
                int(r.index_version),
                r.section_id,
                int(r.seq),
            )
            for r in refs
        ]
    except (ValueError, TypeError):
        raise _bad_request("neighbours needs UUIDs and whole numbers") from None
    if not 1 <= len(datasets) <= MAX_DATASETS or len(refs) > MAX_NEIGHBOUR_REFS:
        raise _bad_request(f"neighbours takes 1 to {MAX_DATASETS} datasets and at most {MAX_NEIGHBOUR_REFS} chunks")
    requested = set(datasets)
    allowed = {d for d in rt.policy.allowed(ctx, datasets) if d in requested}
    answer = {r.chunk_id: Neighbours(None, None) for r in refs}
    wanted = [r for r in refs if r.dataset_id in allowed]
    if not wanted:
        return answer
    try:
        async with rt.chassis.db.tenant_tx(ctx, timeout_s=deadline.left_s()) as tx:
            await tx.execute(
                "SELECT set_config('statement_timeout', %s, true)",
                (f"{deadline.cap_ms(s.statement_timeout_ms, ANSWER_MARGIN_MS)}ms",),
            )
            rows = await (
                await tx.execute(
                    """WITH ref AS (
                         SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::uuid[], %s::int[], %s::text[], %s::int[])
                                AS r(chunk_id, dataset_id, document_id, index_version, section_id, seq))
                       SELECT r.chunk_id::text AS ref_id, c.seq - r.seq AS side,
                              c.chunk_id::text AS chunk_id, c.dataset_id::text AS dataset_id,
                              c.document_id::text AS document_id, c.index_version, c.content_version, c.title,
                              c.heading, c.section_path, c.section_id, c.seq, c.page_from, c.page_to, c.page_offsets,
                              c.kind, c.content, c.overlap_chars
                         FROM ref r
                         JOIN v_retrieval_chunks_v1 c
                           ON c.document_id = r.document_id AND c.index_version = r.index_version
                          AND c.dataset_id = r.dataset_id AND c.section_id IS NOT DISTINCT FROM r.section_id
                          AND c.seq IN (r.seq - 1, r.seq + 1)
                        WHERE c.dataset_id = ANY (%s::uuid[])""",
                    (
                        [r.chunk_id for r in wanted],
                        [r.dataset_id for r in wanted],
                        [r.document_id for r in wanted],
                        [r.index_version for r in wanted],
                        [r.section_id for r in wanted],
                        [r.seq for r in wanted],
                        sorted(allowed),
                    ),
                )
            ).fetchall()
    except (psycopg.Error, PoolTimeout) as err:
        problem = _time_problem(err, deadline)
        if problem is None:
            raise
        raise problem from err
    for row in rows:
        _second_defence(row, allowed, None, "neighbours")
        n = NeighbourChunk(
            chunk_id=row["chunk_id"],
            document_id=row["document_id"],
            dataset_id=row["dataset_id"],
            index_version=row["index_version"],
            content_version=row["content_version"],
            title=row["title"],
            heading=row["heading"],
            section_path=tuple(row["section_path"] or ()),
            section_id=row["section_id"],
            seq=row["seq"],
            page_from=row["page_from"],
            page_to=row["page_to"],
            page_offsets=tuple(row["page_offsets"]) if row["page_offsets"] is not None else None,
            kind=row["kind"],
            text=row["content"],
            overlap_chars=row["overlap_chars"],
        )
        old = answer[row["ref_id"]]
        answer[row["ref_id"]] = Neighbours(n, old.next) if row["side"] < 0 else Neighbours(old.previous, n)
    return answer
