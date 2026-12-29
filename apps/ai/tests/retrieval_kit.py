"""Test helper for retrieval: writes the rows ingestion writes, directly, so retrieval tests do not depend on parsing.

A Corpus belongs to one throw-away tenant. It creates embedding spaces, dataset locks, documents with chunks and their
vectors exactly as ingestion stores them (same tables, same columns, vectors from the offline `local` embedder of the
heading plus the content, L2-normalised). Deletes go through ingestion's own `delete_document`, and indexes through
ingestion's own `ensure_space_index`, so the visibility rules under test are the real ones.
"""

import hashlib
import json
from dataclasses import dataclass, field

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules.gateway.adapters.local import embed_text
from eurus_ai.modules.ingestion import spaces, state
from eurus_ai.modules.retrieval.query_embed import to_halfvec_text

LOCAL_KEY = "local/hash-bow@1536"


@dataclass
class Doc:
    document_id: str
    dataset_id: str
    title: str
    chunk_ids: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)


class Corpus:
    def __init__(self, chassis, admin, org_key: str, org_id: str) -> None:
        self.chassis = chassis
        self.admin = admin
        self.org_key = org_key
        self.org_id = org_id
        # A person's context, as the auth layer builds it from a token.
        self.ctx = TenantContext(org_key=org_key, org_id=org_id, user_id="tester", roles=("Admin",))
        self.spaces: dict[str, dict] = {}

    def t(self, table: str) -> str:
        return f'"t_{self.org_key}".{table}'

    async def rows(self, sql: str, *args) -> list[dict]:
        cur = await self.admin.execute(sql, args)
        if cur.description is None:
            return []
        names = [d.name for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in await cur.fetchall()]

    async def space(
        self, key: str = LOCAL_KEY, dims: int = 1536, floors: tuple[float, float] = (0.03, 0.08), status="ready"
    ) -> str:
        """An embedding space row as ingestion creates it (default: the `local` model's, with its floors)."""
        if key in self.spaces:
            return self.spaces[key]["id"]
        space_id = uuid7()
        await self.admin.execute(
            f"""INSERT INTO {self.t("embedding_spaces")}
                  (embedding_space_id, compatibility_key, model_class, dims, index_name, min_similarity, min_relevance,
                   status)
                VALUES (%s, %s, 'embed.default', %s, %s, %s, %s, %s)""",
            (space_id, key, dims, spaces.index_name_for(space_id), floors[0], floors[1], status),
        )
        self.spaces[key] = {"id": space_id, "dims": dims}
        return space_id

    async def build_index(self, key: str = LOCAL_KEY) -> None:
        """The space's HNSW index, built by ingestion's own code (the exact shape retrieval's query must match)."""
        s = self.spaces[key]
        await self.admin.execute(
            f"UPDATE {self.t('embedding_spaces')} SET status = 'building' WHERE embedding_space_id = %s", (s["id"],)
        )
        [row] = await self.rows(f"SELECT * FROM {self.t('embedding_spaces')} WHERE embedding_space_id = %s", s["id"])
        assert await spaces.ensure_space_index(
            self.chassis.db, TenantContext.for_job(self.org_key, self.org_id, "test"), spaces.space_from_row(row)
        )

    async def dataset(self, key: str = LOCAL_KEY) -> str:
        space_id = await self.space(key) if key not in self.spaces else self.spaces[key]["id"]
        dataset_id = uuid7()
        await self.admin.execute(
            f"INSERT INTO {self.t('dataset_embedding_spaces')} (dataset_id, embedding_space_id) VALUES (%s, %s)",
            (dataset_id, space_id),
        )
        return dataset_id

    async def document(
        self,
        dataset_id: str,
        texts: list[str],
        *,
        title: str = "Doc",
        status: str = "indexed",
        version: int = 1,
        active: bool = True,
        key: str = LOCAL_KEY,
        fts: str = "english",
        headings: list[str] | None = None,
        sections: list[str | None] | None = None,
        overlaps: list[int] | None = None,
        pages: list[tuple[int, int] | None] | None = None,
        vectors: list[str] | None = None,
    ) -> Doc:
        doc = Doc(uuid7(), dataset_id, title)
        space_id = self.spaces[key]["id"]
        await self.admin.execute(
            f"""INSERT INTO {self.t("document_index_states")}
                  (document_id, dataset_id, title, status, latest_attempt, last_index_version, active_index_version,
                   embedding_space_id, chunk_count)
                VALUES (%s, %s, %s, %s, 1, %s, %s, %s, %s)""",
            (doc.document_id, dataset_id, title, status, version, version if active else None, space_id, len(texts)),
        )
        await self.add_version(
            doc,
            texts,
            version,
            key=key,
            fts=fts,
            headings=headings,
            sections=sections,
            overlaps=overlaps,
            pages=pages,
            vectors=vectors,
        )
        return doc

    async def add_version(
        self,
        doc: Doc,
        texts: list[str],
        version: int,
        *,
        key: str = LOCAL_KEY,
        fts: str = "english",
        headings: list[str] | None = None,
        sections: list[str | None] | None = None,
        overlaps: list[int] | None = None,
        pages: list[tuple[int, int] | None] | None = None,
        vectors: list[str] | None = None,
    ) -> list[str]:
        """Chunks and vectors of one index version (without moving the active pointer: that is `activate`)."""
        space = self.spaces[key]
        ids = []
        for seq, text in enumerate(texts):
            cid = state.chunk_id(doc.document_id, version, seq)
            heading = headings[seq] if headings else f"{doc.title} > Part {seq}"
            page = pages[seq] if pages else None
            await self.admin.execute(
                f"""INSERT INTO {self.t("chunks")}
                      (chunk_id, dataset_id, document_id, index_version, content_version, seq, kind, heading, content,
                       content_tokens, section_path, section_id, page_from, page_to, page_offsets, char_start,
                       char_end, overlap_prefix_tokens, language, fts_config, content_hash, metadata)
                    VALUES (%s, %s, %s, %s, 1, %s, 'text', %s, %s, %s, %s, %s, %s, %s, %s, 0, %s, 0, NULL,
                            %s::regconfig, %s, %s)""",
                (
                    cid,
                    doc.dataset_id,
                    doc.document_id,
                    version,
                    seq,
                    heading,
                    text,
                    max(1, len(text) // 4),
                    [doc.title, f"Part {seq}"],
                    sections[seq] if sections else None,
                    page[0] if page else None,
                    page[1] if page else None,
                    [0] * (page[1] - page[0] + 1) if page else None,
                    len(text),
                    fts,
                    hashlib.sha256(f"{heading}\n\n{text}".encode()).hexdigest(),
                    json.dumps({"overlapChars": overlaps[seq] if overlaps else 0}),
                ),
            )
            vector = (
                vectors[seq]
                if vectors
                else to_halfvec_text(embed_text(f"{heading}\n\n{text}" if heading else text, space["dims"]))
            )
            await self.admin.execute(
                f"""INSERT INTO {self.t("chunk_embeddings")} (chunk_id, embedding_space_id, dataset_id, embedding)
                    VALUES (%s, %s, %s, %s::halfvec)""",
                (cid, space["id"], doc.dataset_id, vector),
            )
            ids.append(cid)
        if version == 1 or not doc.chunk_ids:
            doc.chunk_ids, doc.texts = ids, list(texts)
        return ids

    async def set_state(self, doc: Doc, *, status: str, active: int | None) -> None:
        await self.admin.execute(
            f"UPDATE {self.t('document_index_states')} SET status = %s, active_index_version = %s"
            " WHERE document_id = %s",
            (status, active, doc.document_id),
        )

    async def delete(self, doc: Doc) -> None:
        """A delete exactly as ingestion handles the deleted event."""
        async with self.chassis.db.tenant_tx(TenantContext.for_job(self.org_key, self.org_id, "test")) as tx:
            await state.delete_document(tx, doc.dataset_id, doc.document_id)
