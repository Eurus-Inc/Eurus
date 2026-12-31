"""Ingestion end to end on the real database (step 7 design, tests T1-T19).

The control plane is played by the test: it writes the file into a temporary object folder and puts the uploaded or
deleted event into platform.outbox, exactly as its dataset module does. The worker side is the real outbox lease path,
the real parse child and the offline `local` embedder.
"""

import asyncio
import dataclasses
import json
import math
import sys
import time
from pathlib import Path

import pytest

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.objectstore import LocalDiskObjectStore
from eurus_ai.chassis.outbox import Claim, Lease, OutboxEvent
from eurus_ai.chassis.settings import SettingsError
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules import gateway, ingestion
from eurus_ai.modules.ingestion import isolate, pipeline, runtime, spaces, state
from eurus_ai.modules.ingestion.settings import load_ingestion_settings
from eurus_ai.modules.ingestion.sweep import sweep as run_sweep

from .conftest import REPO, bearer
from .pdfs import Page, build_pdf, text_page

UPLOADED = "eurus.dataset.document.uploaded.v1"
DELETED = "eurus.dataset.document.deleted.v1"
MD = b"# Leave policy\n\n" + b"\n\n".join(
    b"## Part %d\n\n" % i
    + b" ".join(b"Rule %d.%d: all of the staff get their annual leave days in each year." % (i, j) for j in range(6))
    for i in range(5)
)


def consumer(name: str):
    return next(c for c in ingestion.consumers if c.name == name)


class Kit:
    def __init__(self, chassis, admin, org_key: str, org_id: str, root: Path) -> None:
        self.chassis = chassis
        self.admin = admin
        self.org_key = org_key
        self.ctx = TenantContext.for_job(org_key, org_id, "test")
        self.root = root

    def t(self, table: str) -> str:
        return f'"t_{self.org_key}".{table}'

    async def upload(
        self,
        data: bytes,
        doc_type: str = "text/markdown",
        *,
        title: str = "Leave policy",
        attempt: int = 1,
        dataset_id: str | None = None,
        document_id: str | None = None,
        key: str | None = None,
        publish: bool = True,
    ) -> dict:
        dataset_id = dataset_id or uuid7()
        document_id = document_id or uuid7()
        key = key or f"t-{self.org_key}/{dataset_id}/{document_id}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        body = {
            "datasetId": dataset_id,
            "documentId": document_id,
            "attempt": attempt,
            "contentVersion": 1,
            "docType": doc_type,
            "title": title,
            "objectKey": key,
        }
        event_id = await self.publish(UPLOADED, document_id, body) if publish else uuid7()
        return {**body, "eventId": event_id}

    async def publish(self, type_: str, document_id: str, body: dict) -> str:
        event_id = uuid7()
        await self.admin.execute(
            "INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (%s, %s, %s, %s, %s)",
            (event_id, self.org_key, type_, f"{self.org_key}/document/{document_id}", json.dumps(body)),
        )
        return event_id

    async def delete(self, doc: dict) -> None:
        await self.publish(DELETED, doc["documentId"], {"datasetId": doc["datasetId"], "documentId": doc["documentId"]})

    async def run(self) -> int:
        """Handles every due uploaded and deleted event (the worker's loop, once)."""
        n = await self.chassis.outbox.poll(consumer("ingestion.deleted"))
        return n + await self.chassis.outbox.poll(consumer("ingestion.uploaded"))

    async def rows(self, sql: str, *args) -> list[dict]:
        cur = await self.admin.execute(sql, args)
        if cur.description is None:
            return []
        names = [d.name for d in cur.description]
        return [dict(zip(names, r, strict=True)) for r in await cur.fetchall()]

    async def doc_state(self, doc: dict) -> dict:
        [row] = await self.rows(
            f"SELECT * FROM {self.t('document_index_states')} WHERE document_id = %s", doc["documentId"]
        )
        return row

    async def visible(self, doc: dict) -> list[dict]:
        return await self.rows(
            f"SELECT * FROM {self.t('v_retrieval_chunks_v1')} WHERE document_id = %s ORDER BY seq", doc["documentId"]
        )

    async def answers(self, doc: dict) -> list[dict]:
        return await self.rows(
            "SELECT type, data FROM platform.outbox WHERE org_key = %s AND type LIKE 'eurus.ingestion.%%'"
            " AND data->>'documentId' = %s ORDER BY created_at, id",
            self.org_key,
            doc["documentId"],
        )

    async def delivery(self, doc: dict) -> dict:
        [row] = await self.rows(
            "SELECT state, attempts, last_error FROM platform.outbox_deliveries"
            " WHERE consumer = 'ingestion.uploaded' AND event_id = %s",
            doc["eventId"],
        )
        return row

    async def make_due(self) -> None:
        await self.admin.execute(
            "UPDATE platform.outbox_deliveries SET available_at = now() WHERE event_id IN"
            " (SELECT id FROM platform.outbox WHERE org_key = %s)",
            (self.org_key,),
        )

    def event(self, doc: dict) -> OutboxEvent:
        body = {k: v for k, v in doc.items() if k != "eventId"}
        return OutboxEvent(doc["eventId"], self.org_key, UPLOADED, f"{self.org_key}/document/{doc['documentId']}", body)

    async def compute(self, doc: dict, attempts: int = 1):
        """The compute half alone (as if the worker stopped before applying)."""
        claim = Claim(event=self.event(doc), attempts=attempts, token=str(uuid7()), worker="test-worker")
        return await pipeline.compute(self.event(doc), self.ctx, Lease(claim))

    async def apply(self, doc: dict, result) -> None:
        async with self.chassis.db.tenant_tx(self.ctx) as tx:
            await pipeline.apply(self.event(doc), self.ctx, result, tx)


@pytest.fixture
async def kit(client, tenants, admin, tmp_path):
    chassis = client.app.state.chassis
    rt = runtime.current()
    saved = (chassis.objects, rt.settings, rt.chassis, rt.child_command, rt.scanner)
    chassis.objects = LocalDiskObjectStore(str(tmp_path), chassis.blocking)
    rt.settings = dataclasses.replace(rt.settings, embed_retry_delays_s=(0.01, 0.01))
    rt.chassis = chassis
    org_key, org_id = await tenants.create()
    assert await chassis.migrator.ensure_ready(org_key)
    yield Kit(chassis, admin, org_key, org_id, tmp_path)
    chassis.objects, rt.settings, rt.chassis, rt.child_command, rt.scanner = saved


# -------------------------------------------------------------------------------------------------- T1: the happy path


async def test_markdown_text_and_pdf_become_searchable_with_their_locators(kit):
    md = await kit.upload(MD, "text/markdown")
    txt = await kit.upload(b"First paragraph about leave.\n\nSecond paragraph about pay.", "text/plain")
    pdf = await kit.upload(
        build_pdf([text_page(1), text_page(2), text_page(3)], outline=[("Intro", 0), ("Details", 1)]),
        "application/pdf",
        title="Handbook",
    )
    assert await kit.run() == 3

    md_chunks = await kit.visible(md)
    assert len(md_chunks) >= 5, "five sections give at least five chunks (FR-ING-003 AC1)"
    assert {tuple(c["section_path"]) for c in md_chunks} == {("Leave policy", f"Part {i}") for i in range(5)}
    assert md_chunks[0]["heading"] == "Leave policy > Leave policy > Part 0"
    assert all(c["page_from"] is None for c in md_chunks)
    pdf_chunks = await kit.visible(pdf)
    assert pdf_chunks[0]["page_from"] == 1 and pdf_chunks[-1]["page_to"] == 3
    assert pdf_chunks[-1]["section_path"] == ["Details"]
    assert md_chunks[0]["fts_config"] == "english", "English text gets English stemming (D-7r)"
    assert (await kit.visible(txt))[0]["fts_config"] == "simple", "too few words to tell: the neutral configuration"

    for doc, n in ((md, len(md_chunks)), (pdf, len(pdf_chunks))):
        st = await kit.doc_state(doc)
        assert st["status"] == "indexed" and st["chunk_count"] == n and st["active_index_version"] == 1
        assert st["title"] == doc["title"] and st["parser_version"] and st["chunker_version"] == "structure@1"
        [answer] = await kit.answers(doc)
        assert answer["type"] == "eurus.ingestion.document.indexed.v1"
        assert answer["data"] == {
            "datasetId": doc["datasetId"],
            "documentId": doc["documentId"],
            "attempt": 1,
            "chunkCount": n,
            "status": "indexed",
        }
    vectors = await kit.rows(
        f"SELECT count(*) AS n, min(vector_dims(embedding)) AS d FROM {kit.t('chunk_embeddings')}"
        " WHERE dataset_id = %s",
        md["datasetId"],
    )
    assert vectors[0]["n"] == len(md_chunks) and vectors[0]["d"] == 1536
    [job] = await kit.rows(f"SELECT * FROM {kit.t('ingestion_jobs')} WHERE document_id = %s", md["documentId"])
    assert job["status"] == "succeeded" and job["progress"] == 100 and job["steps"][0]["timings"]["parseMs"] >= 0
    codes = [r["code"] for r in await kit.rows(f"SELECT code FROM {kit.t('document_processing_log')}")]
    assert "ING-RUN-STARTED" in codes and "ING-INDEXED" in codes


async def test_the_dataset_space_is_locked_and_gets_a_valid_vector_index(kit):
    first = await kit.upload(MD)
    await kit.run()
    second = await kit.upload(b"More text about leave and holidays.", "text/plain", dataset_id=first["datasetId"])
    await kit.run()
    [space] = await kit.rows(f"SELECT * FROM {kit.t('embedding_spaces')}")
    assert space["compatibility_key"] == "local/hash-bow@1536" and space["status"] == "ready"
    assert (space["min_similarity"], space["min_relevance"]) == pytest.approx(runtime.current().settings.local_floors)
    locks = await kit.rows(f"SELECT * FROM {kit.t('dataset_embedding_spaces')}")
    assert len(locks) == 1 and locks[0]["embedding_space_id"] == space["embedding_space_id"]
    [index] = await kit.rows(
        "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) AS def"
        " FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relname = %s",
        f"t_{kit.org_key}",
        space["index_name"],
    )
    assert index["indisvalid"] and "hnsw" in index["def"] and "halfvec_cosine_ops" in index["def"]
    assert "(embedding)::halfvec(1536)" in index["def"] and str(space["embedding_space_id"]) in index["def"]
    [ds] = await kit.rows(f"SELECT * FROM {kit.t('v_retrieval_datasets_v1')}")
    assert ds["ann_ready"] and ds["visible_documents"] == 2 and ds["indexing_documents"] == 0
    assert ds["visible_chunks"] == (await kit.doc_state(first))["chunk_count"] + 1
    assert (await kit.doc_state(second))["embedding_space_id"] == space["embedding_space_id"]


async def test_two_first_documents_of_a_dataset_end_with_one_lock(kit):
    dataset = uuid7()
    a = await kit.upload(MD, dataset_id=dataset)
    b = await kit.upload(b"Another first document.", "text/plain", dataset_id=dataset)
    results = await asyncio.gather(kit.compute(a), kit.compute(b))
    for doc, r in zip((a, b), results, strict=True):
        await kit.apply(doc, r)
    assert len(await kit.rows(f"SELECT * FROM {kit.t('dataset_embedding_spaces')}")) == 1
    assert len(await kit.rows(f"SELECT * FROM {kit.t('embedding_spaces')}")) == 1
    assert (await kit.doc_state(a))["status"] == (await kit.doc_state(b))["status"] == "indexed"


# ------------------------------------------------------------------------------------------------------ T2-T6: fencing


async def test_a_redelivered_event_changes_nothing(kit):
    doc = await kit.upload(MD)
    await kit.run()
    before = await kit.visible(doc)
    await kit.admin.execute(
        "UPDATE platform.outbox_deliveries SET state = 'pending', available_at = now() WHERE event_id = %s",
        (doc["eventId"],),
    )
    await kit.run()
    after = await kit.visible(doc)
    assert [c["chunk_id"] for c in after] == [c["chunk_id"] for c in before]
    assert len(await kit.answers(doc)) == 1, "no second answer"
    [job] = await kit.rows(
        f"SELECT runs, status FROM {kit.t('ingestion_jobs')} WHERE document_id = %s", doc["documentId"]
    )
    assert (job["runs"], job["status"]) == (1, "succeeded"), "the finished job was not run again"


async def test_an_older_attempt_never_overwrites_a_newer_one(kit):
    one = await kit.upload(MD, attempt=1, publish=False)
    late = await kit.compute(one)  # attempt 1 computed (a slow worker), not yet applied
    body = {k: v for k, v in one.items() if k != "eventId"}
    await kit.publish(UPLOADED, one["documentId"], {**body, "attempt": 2})  # the stuck sweep re-announces
    await kit.run()  # attempt 2 runs to the end
    await kit.apply(one, late)  # the late writer arrives
    st = await kit.doc_state(one)
    assert st["latest_attempt"] == 2 and st["status"] == "indexed"
    answers = await kit.answers(one)
    assert [a["data"]["attempt"] for a in answers] == [2], "only the newer attempt answers"
    versions = {c["index_version"] for c in await kit.visible(one)}
    assert versions == {st["active_index_version"]} and len(versions) == 1


async def test_a_late_event_of_an_older_attempt_does_nothing(kit):
    doc = await kit.upload(MD, attempt=2)
    await kit.run()
    body = {k: v for k, v in doc.items() if k != "eventId"}
    await kit.publish(UPLOADED, doc["documentId"], {**body, "attempt": 1})  # arrives after attempt 2 finished
    await kit.run()
    st = await kit.doc_state(doc)
    assert st["latest_attempt"] == 2 and st["active_index_version"] == 1
    assert [a["data"]["attempt"] for a in await kit.answers(doc)] == [2]
    jobs = await kit.rows(f"SELECT attempt FROM {kit.t('ingestion_jobs')} WHERE document_id = %s", doc["documentId"])
    assert [j["attempt"] for j in jobs] == [2], "no job for the older attempt"


@pytest.mark.parametrize(
    "tamper",
    [
        "UPDATE {states} SET status = 'deleted' WHERE document_id = %s",
        "UPDATE {states} SET latest_attempt = 9 WHERE document_id = %s",
        "UPDATE {jobs} SET status = 'superseded' WHERE document_id = %s",
    ],
    ids=["tombstone", "newer attempt", "job no longer running"],
)
async def test_each_part_of_the_fence_stops_the_switch_on_its_own(kit, tamper):
    doc = await kit.upload(MD)
    result = await kit.compute(doc)
    sql = tamper.format(states=kit.t("document_index_states"), jobs=kit.t("ingestion_jobs"))
    await kit.admin.execute(sql, (doc["documentId"],))
    await kit.apply(doc, result)
    assert await kit.answers(doc) == [] and await kit.visible(doc) == []


async def test_during_a_reindex_readers_see_the_old_version_then_the_new_one(kit):
    doc = await kit.upload(MD, attempt=1)
    await kit.run()
    old = {c["chunk_id"] for c in await kit.visible(doc)}
    again = {**doc, "attempt": 2}
    again["eventId"] = await kit.publish(
        UPLOADED, doc["documentId"], {k: v for k, v in again.items() if k != "eventId"}
    )
    pending = await kit.compute(again)
    assert (await kit.doc_state(doc))["status"] == "indexing"
    assert {c["chunk_id"] for c in await kit.visible(doc)} == old, "the old version stays searchable (A7)"
    await kit.apply(again, pending)
    new = {c["chunk_id"] for c in await kit.visible(doc)}
    assert new and new.isdisjoint(old)
    left = await kit.rows(
        f"SELECT DISTINCT index_version FROM {kit.t('chunks')} WHERE document_id = %s", doc["documentId"]
    )
    assert [r["index_version"] for r in left] == [2], "the old version's rows are gone"


async def test_deletes_win_before_during_and_after_indexing(kit):
    after = await kit.upload(MD)
    await kit.run()
    await kit.delete(after)
    await kit.run()
    assert await kit.visible(after) == [] and (await kit.doc_state(after))["status"] == "deleted"

    before = await kit.upload(MD)
    await kit.delete(before)
    await kit.chassis.outbox.poll(consumer("ingestion.deleted"))
    await kit.run()
    assert (await kit.doc_state(before))["status"] == "deleted" and await kit.answers(before) == []

    during = await kit.upload(MD)
    result = await kit.compute(during)  # embedded and written, not yet switched
    await kit.delete(during)
    await kit.chassis.outbox.poll(consumer("ingestion.deleted"))
    await kit.apply(during, result)
    assert await kit.answers(during) == [], "nothing is published"
    rows = await kit.rows(f"SELECT count(*) AS n FROM {kit.t('chunks')} WHERE document_id = %s", during["documentId"])
    assert rows[0]["n"] == 0
    [job] = await kit.rows(f"SELECT status FROM {kit.t('ingestion_jobs')} WHERE document_id = %s", during["documentId"])
    assert job["status"] == "cancelled"


async def test_a_second_run_of_the_same_attempt_reuses_the_vectors(kit, monkeypatch):
    rt = runtime.current()
    rt.settings = dataclasses.replace(rt.settings, embed_batch_size=2)
    doc = await kit.upload(MD)
    first = await kit.compute(doc)  # the worker "died" before applying
    calls = []
    real = gateway.embed

    async def counting(req):
        calls.append(len(req.inputs))
        return await real(req)

    monkeypatch.setattr(gateway, "embed", counting)
    second = await kit.compute(doc)
    assert calls == [], "every vector came from the first run"
    assert second.indexed.details["reusedVectors"] == first.indexed.chunk_count
    assert second.run.index_version == first.run.index_version and second.run.runs == 2
    await kit.apply(doc, second)
    rows = await kit.rows(f"SELECT count(*) AS n FROM {kit.t('chunks')} WHERE document_id = %s", doc["documentId"])
    assert rows[0]["n"] == first.indexed.chunk_count, "one set of chunks"


async def test_on_the_last_attempt_a_lost_batch_answers_failed_instead_of_parking(kit):
    doc = await kit.upload(MD)
    result = await kit.compute(doc, attempts=5)
    assert result.final
    await kit.admin.execute(f"DELETE FROM {kit.t('chunks')} WHERE document_id = %s AND seq = 0", (doc["documentId"],))
    await kit.apply(doc, result)
    [answer] = await kit.answers(doc)
    assert answer["data"]["errorCode"] == "EUR-ING-1019" and answer["data"]["step"] == "write"


async def test_a_build_already_running_elsewhere_is_left_alone(kit):
    await kit.upload(MD)
    await kit.run()
    [row] = await kit.rows(f"SELECT * FROM {kit.t('embedding_spaces')}")
    space = spaces.space_from_row(row)
    async with kit.chassis.db.with_session_lock(spaces._build_lock(space.embedding_space_id)) as locked:
        assert locked
        assert await spaces.ensure_space_index(kit.chassis.db, kit.ctx, space) is False


async def test_a_batch_lost_while_writing_is_caught_before_the_switch(kit, monkeypatch):
    real = state.write_batch
    lost = []

    async def loses_the_first(tx, up, run, space_id, rows, vectors, progress):
        if not lost:
            lost.append(1)
            return True  # says "written" but wrote nothing
        return await real(tx, up, run, space_id, rows, vectors, progress)

    monkeypatch.setattr(state, "write_batch", loses_the_first)
    doc = await kit.upload(MD)
    await kit.run()
    d = await kit.delivery(doc)
    assert d["state"] == "pending" and "EUR-ING-1019" in d["last_error"] and "rows missing" in d["last_error"]


async def test_a_lost_batch_makes_the_switch_retry(kit):
    doc = await kit.upload(MD)
    result = await kit.compute(doc)
    await kit.admin.execute(f"DELETE FROM {kit.t('chunks')} WHERE document_id = %s AND seq = 0", (doc["documentId"],))
    with pytest.raises(state.CountMismatch):
        await kit.apply(doc, result)
    assert (await kit.doc_state(doc))["active_index_version"] is None


# -------------------------------------------------------------------------------------------------- T7, T15: embedding


async def test_rate_limits_are_retried_inside_the_step(kit, monkeypatch):
    real = gateway.embed
    failures = [gateway.GatewayError("EUR-LLM-0006", "slow down", retry_after_seconds=0)] * 2

    async def flaky(req):
        if failures:
            raise failures.pop()
        return await real(req)

    monkeypatch.setattr(gateway, "embed", flaky)
    doc = await kit.upload(MD)
    await kit.run()
    assert (await kit.doc_state(doc))["status"] == "indexed"
    logs = await kit.rows(
        f"SELECT code, details FROM {kit.t('document_processing_log')} WHERE code = 'ING-EMBED-RETRIED'"
    )
    assert logs and logs[0]["details"] == {"retries": 2}


async def test_a_provider_outage_retries_then_the_last_attempt_answers_failed(kit, monkeypatch):
    async def down(req):
        raise gateway.GatewayError("EUR-LLM-0007", "provider down")

    monkeypatch.setattr(gateway, "embed", down)
    doc = await kit.upload(MD)
    await kit.run()
    d = await kit.delivery(doc)
    assert d["state"] == "pending" and d["attempts"] == 1 and "EUR-ING-1017" in d["last_error"]
    assert await kit.answers(doc) == []
    # The fifth and last delivery attempt answers instead of being parked.
    await kit.admin.execute(
        "UPDATE platform.outbox_deliveries SET attempts = 4, available_at = now() WHERE event_id = %s",
        (doc["eventId"],),
    )
    await kit.run()
    [answer] = await kit.answers(doc)
    assert answer["type"] == "eurus.ingestion.document.failed.v1"
    assert answer["data"]["errorCode"] == "EUR-ING-1017" and answer["data"]["step"] == "embed"
    assert (await kit.delivery(doc))["state"] == "applied"


async def test_no_route_for_the_space_fails_at_once(kit, monkeypatch):
    async def refused(req):
        raise gateway.GatewayError("EUR-LLM-0001", "no deployment produces this vector space")

    monkeypatch.setattr(gateway, "embed", refused)
    doc = await kit.upload(MD)
    await kit.run()
    [answer] = await kit.answers(doc)
    assert answer["data"]["errorCode"] == "EUR-ING-1018"
    assert (await kit.doc_state(doc))["status"] == "failed"


@pytest.mark.parametrize("bad", ["nan", "zero", "short"])
async def test_bad_vectors_fail_the_document(kit, monkeypatch, bad):
    real = gateway.embed

    async def broken(req):
        res = await real(req)
        v = list(res.vectors[0])
        v = [math.nan] * len(v) if bad == "nan" else [0.0] * len(v) if bad == "zero" else v[:10]
        return dataclasses.replace(res, vectors=(tuple(v), *res.vectors[1:]))

    monkeypatch.setattr(gateway, "embed", broken)
    doc = await kit.upload(MD)
    await kit.run()
    [answer] = await kit.answers(doc)
    assert answer["data"]["errorCode"] == "EUR-ING-1018"


# ------------------------------------------------------------------------------------------------- T8: the parse child


def fake_child(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


async def test_a_hanging_parser_is_killed_and_fails_on_the_second_time(kit):
    rt = runtime.current()
    rt.settings = dataclasses.replace(rt.settings, parse_timeout_s=1)
    rt.child_command = fake_child("import time; time.sleep(60)")
    doc = await kit.upload(b"tiny", "text/plain")
    t0 = time.monotonic()
    await kit.run()
    assert time.monotonic() - t0 < 10, "the child was killed at its limit (1 s + 30 s per MB)"
    d = await kit.delivery(doc)
    assert d["state"] == "pending" and "EUR-ING-1008" in d["last_error"]
    await kit.make_due()
    await kit.run()
    [answer] = await kit.answers(doc)
    assert answer["data"]["errorCode"] == "EUR-ING-1008" and answer["data"]["step"] == "parse"


@pytest.mark.parametrize(
    "code",
    [
        "import os; os._exit(3)",
        "import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
        "import sys; sys.stdin.buffer.read(); sys.stdout.write('not json')",
        'import sys; sys.stdin.buffer.read(); sys.stdout.write(\'{"ok": {"chunks": 5}}\')',
        'import sys; sys.stdin.buffer.read(); sys.stdout.write(\'{"failure": "EUR-API-0500"}\')',
        # A well-formed answer whose one chunk is not: an unknown kind.
        "import json, sys; sys.stdin.buffer.read(); sys.stdout.write(json.dumps({'ok': {'parser': 'x',"
        " 'ftsConfig': 'simple', 'pagesNeedingOcr': [], 'pagesUnreadable': [], 'warnings': [], 'chunks': [{'seq': 0,"
        " 'kind': 'image', 'heading': '', 'content': 'x', 'contentTokens': 1, 'sectionPath': [], 'sectionId': None,"
        " 'pageFrom': None, 'pageTo': None, 'pageOffsets': None, 'charStart': 0, 'charEnd': 1,"
        " 'overlapPrefixTokens': 0, 'overlapChars': 0}]}}))",
    ],
)
async def test_a_crashing_or_lying_parser_counts_as_a_crash(kit, code):
    runtime.current().child_command = fake_child(code)
    doc = await kit.upload(b"tiny", "text/plain")
    await kit.run()
    await kit.make_due()
    await kit.run()
    [answer] = await kit.answers(doc)
    assert answer["data"]["errorCode"] == "EUR-ING-1009"


async def test_the_child_gets_no_secrets_and_an_oversized_answer_is_refused(monkeypatch):
    monkeypatch.setenv("EURUS_PLATFORM_POSTGRES_URL", "postgresql://secret@db/x")
    env = await isolate.run_child(
        {},
        b"",
        timeout_s=10,
        command=fake_child("import json, os, sys; sys.stdout.write(json.dumps({'ok': dict(os.environ)}))"),
    )
    assert not any(k.startswith("EURUS_") for k in env["ok"])
    # macOS adds __CF_USER_TEXT_ENCODING to every process; nothing else may appear.
    assert set(env["ok"]) - {"__CF_USER_TEXT_ENCODING"} <= {"PATH", "LANG", "PYTHONHASHSEED"}
    monkeypatch.setattr(isolate, "MAX_ANSWER_BYTES", 1000)
    t0 = time.monotonic()
    with pytest.raises(isolate.ChildCrashed, match="too large"):
        # Far more than a pipe holds, and it never stops: the child must be killed at once, not at the time limit.
        await isolate.run_child(
            {}, b"", timeout_s=30, command=fake_child("import sys\nwhile True: sys.stdout.write('x' * 65536)")
        )
    assert time.monotonic() - t0 < 10


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the memory limit (RLIMIT_AS) is Linux only")
async def test_a_parser_that_eats_memory_dies_alone(kit):
    rt = runtime.current()
    rt.settings = dataclasses.replace(rt.settings, parse_memory_mb=256)
    rt.child_command = fake_child(
        "import json, resource, sys; sys.stdin.buffer.readline();"
        " resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20)); x = bytearray(1 << 30)"
    )
    doc = await kit.upload(b"tiny", "text/plain")
    await kit.run()
    assert "EUR-ING-1009" in (await kit.delivery(doc))["last_error"]


# --------------------------------------------------------------------------------------------------- T9, T13: failures


@pytest.mark.parametrize(
    "data,doc_type,code",
    [
        (build_pdf([Page(image=True)]), "application/pdf", "EUR-ING-1012"),
        (b"%PDF-1.7 broken", "application/pdf", "EUR-ING-1011"),
        (b"PK\x03\x04 a zip file", "application/pdf", "EUR-ING-1005"),
        (b"\x7fELF binary", "text/plain", "EUR-ING-1005"),
        (b"#!/bin/sh\necho hi", "text/markdown", "EUR-ING-1005"),
        (b"   \n\n  ", "text/plain", "EUR-ING-1007"),
        (b"some text", "application/msword", "EUR-ING-1005"),
    ],
)
async def test_permanent_failures_answer_failed_with_their_code(kit, data, doc_type, code):
    doc = await kit.upload(data, doc_type)
    await kit.run()
    [answer] = await kit.answers(doc)
    assert answer["type"] == "eurus.ingestion.document.failed.v1" and answer["data"]["errorCode"] == code
    st = await kit.doc_state(doc)
    assert st["status"] == "failed" and st["error_code"] == code and st["active_index_version"] is None
    [log] = await kit.rows(f"SELECT level, code, message FROM {kit.t('document_processing_log')} WHERE level = 'error'")
    assert log["code"] == code and data.decode("latin-1")[:8] not in log["message"], "no content in the log"
    if doc_type not in ("application/pdf", "text/plain", "text/markdown"):
        locks = await kit.rows(f"SELECT 1 FROM {kit.t('dataset_embedding_spaces')}")
        assert locks == [], "a type we never parse does not lock the dataset to a model"


async def test_a_partly_scanned_pdf_is_partially_indexed_and_names_the_pages(kit):
    doc = await kit.upload(build_pdf([text_page(1), Page(image=True), text_page(3)]), "application/pdf")
    await kit.run()
    st = await kit.doc_state(doc)
    assert st["status"] == "partially_indexed"
    [answer] = await kit.answers(doc)
    assert answer["data"]["status"] == "partially_indexed"
    [warn] = await kit.rows(
        f"SELECT details FROM {kit.t('document_processing_log')} WHERE code = 'ING-PDF-PAGES-NEED-OCR'"
    )
    assert warn["details"] == {"pages": [2]}


async def test_a_key_of_another_tenant_or_document_is_refused(kit):
    other = await kit.upload(b"hello", "text/plain", key="t-someoneelse/x/y")
    await kit.run()
    assert (await kit.answers(other))[0]["data"]["errorCode"] == "EUR-ING-1002"
    missing = await kit.upload(b"hello", "text/plain")
    (kit.root / missing["objectKey"]).unlink()
    await kit.run()
    assert (await kit.answers(missing))[0]["data"]["errorCode"] == "EUR-ING-1001"
    big = await kit.upload(b"x" * 2000, "text/plain")
    runtime.current().settings = dataclasses.replace(runtime.current().settings, max_file_bytes=1000)
    await kit.run()
    assert (await kit.answers(big))[0]["data"]["errorCode"] == "EUR-ING-1003"


async def test_a_malformed_event_is_parked(kit):
    event_id = await kit.publish(UPLOADED, uuid7(), {"documentId": "not-a-uuid"})
    await kit.publish(DELETED, uuid7(), {"datasetId": "x"})
    await kit.run()
    rows = await kit.rows(
        "SELECT consumer, state FROM platform.outbox_deliveries d JOIN platform.outbox o ON o.id = d.event_id"
        " WHERE o.org_key = %s ORDER BY consumer",
        kit.org_key,
    )
    assert {(r["consumer"], r["state"]) for r in rows} == {
        ("ingestion.deleted", "parked"),
        ("ingestion.uploaded", "parked"),
    }
    assert event_id


# --------------------------------------------------------------------------------------------------- T16: the read API


async def test_the_read_api(kit, client, signer):
    doc = await kit.upload(MD)
    await kit.run()
    admin_token = bearer(signer.tenant_token(kit.org_key, kit.ctx.org_id, ["DatasetAdmin"]))
    jobs = await client.get(f"/api/v1/ingestion/jobs?documentId={doc['documentId']}", headers=admin_token)
    assert jobs.status_code == 200
    [job] = jobs.json()["items"]
    assert job["status"] == "succeeded" and job["attempt"] == 1
    one = await client.get(f"/api/v1/ingestion/jobs/{job['jobId']}", headers=admin_token)
    assert one.json()["jobId"] == job["jobId"]

    page1 = await client.get(f"/api/v1/ingestion/documents/{doc['documentId']}/chunks?limit=2", headers=admin_token)
    body = page1.json()
    assert [c["seq"] for c in body["items"]] == [0, 1] and body["nextAfter"] == 1
    page2 = await client.get(
        f"/api/v1/ingestion/documents/{doc['documentId']}/chunks?after=1&limit=100", headers=admin_token
    )
    assert page2.json()["items"][0]["seq"] == 2 and page2.json()["nextAfter"] is None
    logs = await client.get(f"/api/v1/ingestion/documents/{doc['documentId']}/logs?level=info", headers=admin_token)
    assert {e["code"] for e in logs.json()["items"]} >= {"ING-RUN-STARTED", "ING-INDEXED"}

    user = bearer(signer.tenant_token(kit.org_key, kit.ctx.org_id, ["User"]))
    assert (await client.get(f"/api/v1/ingestion/jobs?documentId={doc['documentId']}", headers=user)).status_code == 403
    missing = await client.get(f"/api/v1/ingestion/jobs/{uuid7()}", headers=admin_token)
    assert missing.status_code == 404 and missing.json()["code"] == "EUR-ING-1404"


async def test_another_tenant_sees_nothing(kit, client, signer, tenants):
    doc = await kit.upload(MD)
    await kit.run()
    other_key, other_id = await tenants.create()
    token = bearer(signer.tenant_token(other_key, other_id, ["OrgAdmin"]))
    res = await client.get(f"/api/v1/ingestion/documents/{doc['documentId']}/chunks", headers=token)
    assert res.status_code == 404


# ------------------------------------------------------------------------------------------------------ T17: contracts


def _check(schema: dict, data: dict) -> None:
    """Enough of JSON Schema for our event schemas: required, no extra members, types, enums, patterns, minimum."""
    import re

    assert set(schema["required"]) <= set(data), "required members"
    if schema.get("additionalProperties") is False:
        assert set(data) <= set(schema["properties"]), "no other members"
    kinds = {"string": str, "integer": int}
    for name, value in data.items():
        rule = schema["properties"][name]
        assert isinstance(value, kinds[rule["type"]]), name
        if "enum" in rule:
            assert value in rule["enum"], name
        if "pattern" in rule:
            assert re.fullmatch(rule["pattern"], value), name
        if "minimum" in rule:
            assert value >= rule["minimum"], name


async def test_published_events_match_their_contracts(kit):
    ok = await kit.upload(MD)
    bad = await kit.upload(b"%PDF-1.7 broken", "application/pdf")
    await kit.run()
    for doc in (ok, bad):
        [answer] = await kit.answers(doc)
        schema = json.loads((REPO / "contracts/events" / f"{answer['type']}.json").read_text())
        _check(schema, answer["data"])


def test_every_failure_code_is_registered_with_its_step():
    from eurus_ai.modules.ingestion.errors import CODES

    registry = json.loads((REPO / "contracts/errors.json").read_text())
    assert set(CODES) <= set(registry)
    steps = json.loads((REPO / "contracts/events/eurus.ingestion.document.failed.v1.json").read_text())
    assert {s for s, _ in CODES.values()} <= set(steps["properties"]["step"]["enum"])


# ----------------------------------------------------------------------------------------------------- sweep, settings


async def test_the_sweep_removes_leftovers_and_builds_missing_indexes(kit):
    doc = await kit.upload(MD)
    await kit.run()
    st = await kit.doc_state(doc)
    # A leftover version (as a crash at the worst moment would leave it), an hour old.
    await kit.admin.execute(
        f"""INSERT INTO {kit.t("chunks")} (chunk_id, dataset_id, document_id, index_version, content_version, seq, kind,
              content, content_tokens, content_hash, created_at)
            VALUES (%s, %s, %s, 9, 1, 0, 'text', 'left behind', 3, 'h', now() - interval '2 hours')""",
        (uuid7(), doc["datasetId"], doc["documentId"]),
    )
    [space] = await kit.rows(f"SELECT * FROM {kit.t('embedding_spaces')}")
    await kit.admin.execute(f'DROP INDEX "t_{kit.org_key}".{space["index_name"]}')
    await kit.admin.execute(f"UPDATE {kit.t('embedding_spaces')} SET status = 'building'")
    result = await run_sweep(kit.chassis)
    assert result["removedChunks"] >= 1 and result["indexesBuilt"] >= 1
    left = await kit.rows(
        f"SELECT DISTINCT index_version FROM {kit.t('chunks')} WHERE document_id = %s", doc["documentId"]
    )
    assert [r["index_version"] for r in left] == [st["active_index_version"]]
    assert (await kit.rows(f"SELECT status FROM {kit.t('embedding_spaces')}"))[0]["status"] == "ready"


def test_the_run_limit_must_stay_below_the_control_planes_stuck_timeout():
    assert load_ingestion_settings({}).run_limit_s == 1200
    with pytest.raises(SettingsError, match="below the control plane's stuck timeout"):
        load_ingestion_settings({"EURUS_INGESTION_RUN_LIMIT_S": "1800"})
    with pytest.raises(SettingsError):
        load_ingestion_settings({"EURUS_INGESTION_RUN_LIMIT_S": "900", "EURUS_CONTROL_INDEXING_TIMEOUT_MINUTES": "10"})
    assert load_ingestion_settings({}).parse_timeout_for(3 * 1024 * 1024) == 210


def test_the_new_settings_have_the_mbd_defaults_and_are_checked():
    s = load_ingestion_settings({})
    assert (s.lease_s, s.sweep_interval_s, s.hnsw_m, s.hnsw_ef_construction) == (60, 3600, 16, 128)
    assert (s.chunking.size, s.chunking.overlap, s.chunking.min_tokens, s.chunking.table_max) == (512, 64, 50, 1024)
    assert s.floors_for("openai/text-embedding-3-large@1536") == (0.20, 0.40)
    assert s.floors_for("local/hash-bow@1536") == (0.03, 0.08)
    custom = load_ingestion_settings(
        {"EURUS_INGESTION_CHUNK_SIZE_TOKENS": "256", "EURUS_INGESTION_MIN_RELEVANCE": "0.5"}
    )
    assert custom.chunking.size == 256 and custom.floors[1] == 0.5
    with pytest.raises(SettingsError, match="from 0 to 1"):
        load_ingestion_settings({"EURUS_INGESTION_MIN_RELEVANCE": "2"})
    with pytest.raises(SettingsError, match="OVERLAP"):
        load_ingestion_settings(
            {"EURUS_INGESTION_CHUNK_SIZE_TOKENS": "128", "EURUS_INGESTION_CHUNK_OVERLAP_TOKENS": "100"}
        )


def test_the_migration_explains_a_missing_vector_extension():
    from eurus_ai.modules.ingestion.migrations import V1

    assert "insufficient_privilege" in V1 and "CREATE EXTENSION vector SCHEMA public" in V1


# ---------------------------------------------------------------------------------------------------------- T18: speed


async def test_a_hundred_page_pdf_is_indexed_quickly(kit):
    pdf = build_pdf([text_page(n, words=240) for n in range(1, 101)])
    doc = await kit.upload(pdf, "application/pdf", title="Big manual")
    t0 = time.monotonic()
    await kit.run()
    elapsed = time.monotonic() - t0
    st = await kit.doc_state(doc)
    assert st["status"] == "indexed" and st["page_count"] == 100
    assert elapsed < 30, f"100 pages took {elapsed:.1f} s"


async def test_the_worker_runs_periodic_jobs_under_their_lock(client):
    from eurus_ai.chassis.jobs import PeriodicJob
    from eurus_ai.modules import registered_jobs
    from eurus_ai.worker import Worker

    assert [j.name for j in registered_jobs()] == [
        "ingestion.sweep",
        "retrieval.querylog_retention",
        "orchestrator.delivery_retention",
    ]
    chassis = client.app.state.chassis
    ran = asyncio.Event()

    async def job(ch):
        assert ch is chassis
        ran.set()
        return {"ok": 1}

    worker = Worker(chassis, [], [PeriodicJob("test.job", every_s=1, lock_key=7340199, run=job)])
    task = asyncio.ensure_future(worker._periodic(worker._jobs[0]))
    await asyncio.wait_for(ran.wait(), 5)
    worker._stopping.set()
    await asyncio.wait_for(task, 5)


def test_every_ingestion_route_is_in_the_contract():
    import yaml

    spec = yaml.safe_load((REPO / "contracts/openapi/ai.yaml").read_text())
    routes = {(r.path, m.lower()) for r in ingestion.router.routes for m in r.methods}
    declared = {(p, m) for p, ops in spec["paths"].items() for m in ops if p.startswith("/api/v1/ingestion")}
    assert routes == declared
