"""The search statement: both channels, the pool and the cosine of every candidate in ONE SQL statement per embedding
space (step 8 design, section 11; decision D-8i). The only file whose SQL reads ingestion's chunk and vector views.

Why one statement:
  - one round trip to the database instead of three or four;
  - one SNAPSHOT: a delete or a version switch that commits during the search cannot make the two channels see
    different data (the chassis's tenant pin runs a SELECT first, so REPEATABLE READ is impossible; separate statements
    would each see a newer snapshot);
  - one pooled connection, held for tens of milliseconds.

Its shape, in order of the WITH parts:
  dense_raw      the nearest vectors of the space: an exact scan, or the space's HNSW index (see below)
  dense_visible  only chunks that are visible (ingestion's view), in the searched datasets and documents
  dense          above the space's recall floor, the best `k` (50), ranked by distance
  lex_strict     "all of these words" (websearch_to_tsquery), English or simple per chunk, the best `k`
  lex_relaxed    "any of these words", only when the strict part found fewer than `relax_below` (10)
  lexical        strict hits first, then relaxed ones, the best `k`, ranked
  pool           every chunk either channel found (at most 2k)
  stats          counts for the diagnostics
The answer is one row per candidate (with the stats repeated), or a single row of stats when nothing was found.

What is written into the SQL text and what is a parameter (rule R8): the question, the relaxed words, the vector, the
dataset and document ids are always PARAMETERS. Only the HNSW form writes the space id and the vector size into the
text, because the partial index can only be matched against a constant and a type size cannot be a parameter; both
come from ingestion's own embedding_spaces row, never from a request, and are checked here (a UUID, a whole number).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from psycopg import sql

from eurus_ai.chassis.db import Conn

from .scope import Group

# A chunk's keyword configuration: `english` (stems words, drops stop words) or `simple`; the question is parsed both
# ways and each chunk is matched with the query of its own configuration, so no language detection is needed.
_LEXICAL = """
lex_strict AS (
  SELECT c.chunk_id,
         ts_rank_cd(c.tsv, CASE WHEN c.fts_config = 'english'::regconfig
                                THEN websearch_to_tsquery('english', %(q)s)
                                ELSE websearch_to_tsquery('simple', %(q)s) END, 32) AS lex
  FROM   v_retrieval_chunks_v1 c
  WHERE  c.dataset_id = ANY (%(ds)s::uuid[])
  AND    (%(docs)s::uuid[] IS NULL OR c.document_id = ANY (%(docs)s::uuid[]))
  AND    ((c.fts_config =  'english'::regconfig AND c.tsv @@ websearch_to_tsquery('english', %(q)s))
       OR (c.fts_config <> 'english'::regconfig AND c.tsv @@ websearch_to_tsquery('simple', %(q)s)))
  ORDER  BY lex DESC, c.chunk_id
  LIMIT  %(k)s
),
lex_relaxed AS (
  SELECT c.chunk_id,
         ts_rank_cd(c.tsv, CASE WHEN c.fts_config = 'english'::regconfig
                                THEN to_tsquery('english', %(any)s)
                                ELSE to_tsquery('simple', %(any)s) END, 32) AS lex
  FROM   v_retrieval_chunks_v1 c
  -- Evaluated once; when it is false PostgreSQL skips this scan entirely. An "any word" query over common words can
  -- match thousands of rows, so it runs only when the strict pass found too little.
  WHERE  (SELECT count(*) FROM lex_strict) < %(relax_below)s
  AND    c.dataset_id = ANY (%(ds)s::uuid[])
  AND    (%(docs)s::uuid[] IS NULL OR c.document_id = ANY (%(docs)s::uuid[]))
  AND    ((c.fts_config =  'english'::regconfig AND c.tsv @@ to_tsquery('english', %(any)s))
       OR (c.fts_config <> 'english'::regconfig AND c.tsv @@ to_tsquery('simple', %(any)s)))
  AND    c.chunk_id NOT IN (SELECT chunk_id FROM lex_strict)
  ORDER  BY lex DESC, c.chunk_id
  LIMIT  %(k)s
),"""

# `semantic` mode: the same shape with empty keyword parts, so the rest of the statement does not change.
_NO_LEXICAL = """
lex_strict AS (SELECT NULL::uuid AS chunk_id, NULL::real AS lex WHERE false),
lex_relaxed AS (SELECT NULL::uuid AS chunk_id, NULL::real AS lex WHERE false),"""

# The exact form scans every vector of the space that belongs to a visible chunk of the searched datasets (and
# documents). "+ 0" makes the ORDER BY an expression no index can serve, so the planner never swaps in the
# approximate index here.
_DENSE_EXACT = """
  SELECT e.chunk_id, (e.embedding <=> %(qv)s::halfvec) AS dist
  FROM   v_retrieval_vectors_v1 e
  JOIN   v_retrieval_chunks_v1 c ON c.chunk_id = e.chunk_id
  WHERE  e.embedding_space_id = %(space)s::uuid
  AND    c.dataset_id = ANY (%(ds)s::uuid[])
  AND    (%(docs)s::uuid[] IS NULL OR c.document_id = ANY (%(docs)s::uuid[]))
  ORDER  BY (e.embedding <=> %(qv)s::halfvec) + 0
  LIMIT  %(k_raw)s"""

# The HNSW form: the expression, the operator and the predicate are EXACTLY those of the space's partial index
# (ingestion's spaces.py), or the planner cannot use it:
#   - the size in the cast and the space id are constants in the text;
#   - the ORDER BY is "distance to the question's vector" itself, bare: no tie-break column (an index cannot serve
#     "distance, then id"), the next part sorts again;
#   - the visibility join is OUTSIDE (in dense_visible), so the index is not one side of a join. The space's index
#     holds almost only visible rows (old versions are deleted at the switch); `k_raw` = 2k leaves room for rows of a
#     version still being written.
_DENSE_HNSW = """
  SELECT e.chunk_id, (e.embedding::halfvec({dims}) <=> %(qv)s::halfvec({dims})) AS dist
  FROM   v_retrieval_vectors_v1 e
  WHERE  e.embedding_space_id = {space}::uuid
  AND    e.dataset_id = ANY (%(ds)s::uuid[])
  ORDER  BY e.embedding::halfvec({dims}) <=> %(qv)s::halfvec({dims})
  LIMIT  %(k_raw)s"""

_BODY = """
dense_visible AS (
  SELECT r.chunk_id, r.dist
  FROM   dense_raw r
  JOIN   v_retrieval_chunks_v1 c ON c.chunk_id = r.chunk_id
  WHERE  c.dataset_id = ANY (%(ds)s::uuid[])
  AND    (%(docs)s::uuid[] IS NULL OR c.document_id = ANY (%(docs)s::uuid[]))
),
dense AS (
  SELECT chunk_id, 1 - dist AS similarity, row_number() OVER (ORDER BY dist, chunk_id) AS rank
  FROM   dense_visible
  WHERE  1 - dist >= %(min_similarity)s          -- the space's recall floor, outside the index scan
  ORDER  BY dist, chunk_id
  LIMIT  %(k)s
),{lexical}
lexical AS (                                     -- strict hits always rank above relaxed ones
  SELECT chunk_id, lex, row_number() OVER (ORDER BY strict DESC, lex DESC, chunk_id) AS rank
  FROM  (SELECT chunk_id, lex, true  AS strict FROM lex_strict
         UNION ALL
         SELECT chunk_id, lex, false AS strict FROM lex_relaxed) x
  ORDER  BY rank
  LIMIT  %(k)s
),
pool AS (SELECT chunk_id FROM dense UNION SELECT chunk_id FROM lexical),
stats AS (
  SELECT (SELECT count(*) FROM dense_raw)                                        AS n_raw,
         (SELECT count(*) FROM dense_visible)                                    AS n_visible,
         (SELECT count(*) FROM dense_visible WHERE 1 - dist >= %(min_similarity)s) AS n_above_floor,
         (SELECT count(*) FROM lex_strict)                                       AS n_strict,
         (SELECT count(*) FROM lex_relaxed)                                      AS n_relaxed
)
SELECT s.n_raw, s.n_visible, s.n_above_floor, s.n_strict, s.n_relaxed, x.*
FROM   stats s
LEFT   JOIN (
  SELECT c.chunk_id::text AS chunk_id, c.dataset_id::text AS dataset_id, c.document_id::text AS document_id,
         c.index_version, c.content_version, c.seq, c.kind, c.title, c.heading, c.content, c.section_path,
         c.section_id, c.page_from, c.page_to, c.page_offsets, c.overlap_chars,
         d.rank AS dense_rank, l.rank AS lexical_rank, l.lex,
         1 - (e.embedding <=> %(qv)s::halfvec) AS similarity          -- the cosine of EVERY candidate (MBD ADR-237)
  FROM   pool p
  JOIN   v_retrieval_chunks_v1 c ON c.chunk_id = p.chunk_id
  LEFT   JOIN dense   d ON d.chunk_id = p.chunk_id
  LEFT   JOIN lexical l ON l.chunk_id = p.chunk_id
  LEFT   JOIN v_retrieval_vectors_v1 e ON e.chunk_id = p.chunk_id AND e.embedding_space_id = %(space)s::uuid
) x ON true"""


@dataclass(frozen=True, slots=True)
class Plan:
    form: str  # "exact" or "ann"
    query: sql.Composed
    params: dict


def choose_form(group: Group, *, exact_max_chunks: int, has_document_filter: bool) -> str:
    """Exact search is always correct and fast enough up to 20,000 visible chunks; the index is used only above that,
    when it is valid. A document filter also takes the exact form: the index scan would find the space's nearest
    vectors first and could miss every chunk of a few named documents."""
    if has_document_filter or not group.ann_ready or group.visible_chunks <= exact_max_chunks:
        return "exact"
    return "ann"


def build(
    group: Group,
    *,
    vector_text: str,
    question: str | None,  # for websearch_to_tsquery; None turns the strict pass off (nothing to look for)
    relaxed: str | None,
    document_ids: Sequence[str] | None,
    mode: str,
    k: int,
    relax_below: int,
    form: str,
) -> Plan:
    if form == "ann":
        dims = int(group.dims)
        if not 8 <= dims <= 4000:
            raise ValueError("an embedding space's size must be 8 to 4,000")
        space = str(uuid.UUID(group.embedding_space_id))  # raises on anything but a UUID
        dense_raw = sql.SQL(_DENSE_HNSW).format(dims=sql.Literal(dims), space=sql.Literal(space))
    else:
        dense_raw = sql.SQL(_DENSE_EXACT)
    body = sql.SQL(_BODY).format(lexical=sql.SQL(_LEXICAL if mode == "hybrid" else _NO_LEXICAL))
    query = sql.SQL("WITH dense_raw AS MATERIALIZED ({dense_raw}\n),{body}").format(dense_raw=dense_raw, body=body)
    params = {
        "qv": vector_text,
        "space": group.embedding_space_id,
        "ds": list(group.dataset_ids),
        "docs": list(document_ids) if document_ids else None,
        "min_similarity": group.min_similarity,
        "q": question,
        "any": relaxed,
        "k": k,
        "k_raw": 2 * k,
        "relax_below": relax_below,
    }
    return Plan(form, query, params)


async def set_limits(
    tx: Conn, *, statement_timeout_ms: int, ef_search: int, iterative_scan: str, max_scan_tuples: int
) -> None:
    """SET LOCAL for this transaction only (`set_config(..., true)`): the limits end with it and can never leak to the
    next user of the pooled connection."""
    await tx.execute(
        "SELECT set_config('statement_timeout', %s, true), set_config('hnsw.ef_search', %s, true),"
        " set_config('hnsw.iterative_scan', %s, true), set_config('hnsw.max_scan_tuples', %s, true)",
        (f"{statement_timeout_ms}ms", str(ef_search), iterative_scan, str(max_scan_tuples)),
    )


async def run(tx: Conn, plan: Plan) -> list[dict]:
    return await (await tx.execute(plan.query, plan.params)).fetchall()
