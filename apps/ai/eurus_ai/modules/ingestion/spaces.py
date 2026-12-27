"""Embedding spaces and the dataset lock (step 7 design, section 14.1; decisions D-7o and D-8b A5, A6).

A dataset is locked to ONE embedding space when its first document is indexed: the model class's current deployment
and its vector size, named by the gateway's `vector_space_id` (for example "local/hash-bow@1536"). From then on every
vector of that dataset is made in that space, and the gateway refuses (no route) rather than silently use another
model. Changing a dataset's model is a re-embed, which is not part of step 7.

Each space also gets its own partial HNSW index on chunk_embeddings, created here when the space is created (A6), with
exactly the shape retrieval's query uses (step 8 design, section 11.2):

    CREATE INDEX CONCURRENTLY ix_ce_hnsw_<id> ON t_<org>.chunk_embeddings
      USING hnsw ((embedding::halfvec(<dims>)) halfvec_cosine_ops) WITH (m = 16, ef_construction = 128)
      (m and ef_construction are settings; 16 and 128 are the MBD's values for chunks, §20.5.3)
      WHERE embedding_space_id = '<id>'

CONCURRENTLY, so writes to the table never wait for the build; it cannot run inside a transaction, so it runs on its
own connection after the space row is committed. A build that fails leaves an invalid index; the hourly sweep drops it
and builds it again. Until the index is valid the space stays `building` and retrieval searches it exactly.
"""

import logging
from dataclasses import dataclass

from psycopg import sql

from eurus_ai.chassis.db import Conn, Database
from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules import gateway

from . import runtime
from .errors import PermanentFailure

log = logging.getLogger("eurus_ai.ingestion")


@dataclass(frozen=True, slots=True)
class Space:
    embedding_space_id: str
    compatibility_key: str
    model_class: str
    dims: int
    index_name: str
    status: str


def space_from_row(r: dict) -> Space:
    return Space(
        embedding_space_id=str(r["embedding_space_id"]),
        compatibility_key=r["compatibility_key"],
        model_class=r["model_class"],
        dims=r["dims"],
        index_name=r["index_name"],
        status=r["status"],
    )


_SELECT_LOCK = """SELECT s.embedding_space_id, s.compatibility_key, s.model_class, s.dims, s.index_name, s.status
                    FROM dataset_embedding_spaces l JOIN embedding_spaces s USING (embedding_space_id)
                   WHERE l.dataset_id = %s"""


async def dataset_space(tx: Conn, dataset_id: str, floors: tuple[float, float] | None = None) -> tuple[Space, bool]:
    """The dataset's locked space, creating the space and the lock on its first document. Returns (space, created)
    where `created` means this call inserted the space row (so it should build the space's index).

    `floors` are the (min_similarity, min_relevance) a new space starts with (step 8's defaults, A5); None takes
    them from the ingestion settings.

    Raises PermanentFailure(EUR-ING-1018) if the gateway has no embedding deployment at all.
    """
    row = await (await tx.execute(_SELECT_LOCK, (dataset_id,))).fetchone()
    if row is not None:
        return space_from_row(row), False
    chain = gateway.resolve("embed.default")
    if not chain.chain:
        raise PermanentFailure("EUR-ING-1018")
    profile = chain.chain[0].profile
    key = profile.vector_space_id
    dims = profile.embedding_dims
    if not key or not dims or not 8 <= dims <= 4000:
        raise PermanentFailure("EUR-ING-1018")
    space_id = uuid7()
    low, high = floors or runtime.current().settings.floors_for(key)
    inserted = await (
        await tx.execute(
            """INSERT INTO embedding_spaces
                 (embedding_space_id, compatibility_key, model_class, dims, index_name, min_similarity, min_relevance)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (compatibility_key) DO NOTHING RETURNING embedding_space_id""",
            (space_id, key, "embed.default", dims, index_name_for(space_id), low, high),
        )
    ).fetchone()
    found = await (
        await tx.execute("SELECT embedding_space_id FROM embedding_spaces WHERE compatibility_key = %s", (key,))
    ).fetchone()
    # Two first documents racing: both insert the lock "if none yet", then both read back the one that won.
    await tx.execute(
        "INSERT INTO dataset_embedding_spaces (dataset_id, embedding_space_id) VALUES (%s, %s)"
        " ON CONFLICT (dataset_id) DO NOTHING",
        (dataset_id, found["embedding_space_id"]),
    )
    row = await (await tx.execute(_SELECT_LOCK, (dataset_id,))).fetchone()
    return space_from_row(row), inserted is not None


def index_name_for(space_id: str) -> str:
    # The random end of the UUIDv7, not its start: the first characters are a timestamp and repeat for a minute.
    return "ix_ce_hnsw_" + space_id.replace("-", "")[-12:]


def _build_lock(space_id: str) -> int:
    # One session lock per space, so only one process builds (or drops) its index at a time. While a build runs the
    # index is "invalid" too, and a second process must not mistake it for a failed build and drop it.
    return int(space_id.replace("-", "")[-15:], 16)


async def ensure_space_index(db: Database, ctx: TenantContext, space: Space) -> bool:
    """Builds the space's HNSW index if it is missing or invalid, then marks the space ready. True when ready; False
    when another process is building it right now."""
    async with db.with_session_lock(_build_lock(space.embedding_space_id)) as locked:
        if not locked:
            return False
        return await _ensure_space_index(db, ctx, space)


async def _ensure_space_index(db: Database, ctx: TenantContext, space: Space) -> bool:
    schema = ctx.postgres_schema
    async with db.tenant_tx(ctx) as tx:
        row = await (
            await tx.execute(
                "SELECT i.indisvalid AS valid FROM pg_index i WHERE i.indexrelid = to_regclass(%s)",
                (space.index_name,),
            )
        ).fetchone()
    if row is not None and not row["valid"]:
        # A build that failed half-way leaves an invalid index that IF NOT EXISTS would skip forever.
        await db.execute_outside_transaction(
            sql.SQL("DROP INDEX CONCURRENTLY IF EXISTS {}.{}").format(
                sql.Identifier(schema), sql.Identifier(space.index_name)
            ),
            statement_timeout_ms=0,
        )
        row = None
    if row is None:
        await db.execute_outside_transaction(
            sql.SQL(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS {index} ON {schema}.chunk_embeddings"
                " USING hnsw ((embedding::halfvec({dims})) halfvec_cosine_ops)"
                " WITH (m = {m}, ef_construction = {ef})"
                " WHERE embedding_space_id = {space}::uuid"
            ).format(
                index=sql.Identifier(space.index_name),
                schema=sql.Identifier(schema),
                dims=sql.Literal(int(space.dims)),
                m=sql.Literal(runtime.current().settings.hnsw_m),
                ef=sql.Literal(runtime.current().settings.hnsw_ef_construction),
                space=sql.Literal(space.embedding_space_id),
            ),
            statement_timeout_ms=0,
        )
    async with db.tenant_tx(ctx) as tx:
        # Ready only if the index really is usable (a build can end without error and still be invalid).
        ready = await (
            await tx.execute(
                """UPDATE embedding_spaces SET status = 'ready'
                    WHERE embedding_space_id = %s AND status = 'building'
                      AND EXISTS (SELECT 1 FROM pg_index i WHERE i.indexrelid = to_regclass(%s) AND i.indisvalid)
                   RETURNING 1""",
                (space.embedding_space_id, space.index_name),
            )
        ).fetchone()
    return ready is not None or space.status == "ready"


async def ensure_space_index_quietly(db: Database, ctx: TenantContext, space: Space) -> None:
    """The same, but a failure only logs: a document never fails because its space's index could not be built (the
    exact search works without it, and the sweep tries again)."""
    try:
        await ensure_space_index(db, ctx, space)
    except Exception as err:  # noqa: BLE001 - see the docstring
        log.warning(
            "the vector index of embedding space %s could not be built yet: %s",
            space.embedding_space_id,
            type(err).__name__,
        )
