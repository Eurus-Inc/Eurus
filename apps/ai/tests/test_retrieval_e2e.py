"""Retrieval over documents indexed by the REAL ingestion pipeline, the evaluation set and the benchmark (step 8 design,
tests T21 and T22; decisions N1 and N2).

The control plane is played as in the ingestion tests: the file is written to a temporary object folder and the
uploaded event is put in platform.outbox; the real worker path parses, chunks and embeds it with the offline `local`
model. Then the search runs through the real route or `retrieve()`.
"""

import dataclasses
import statistics
import time

import pytest

from eurus_ai.chassis.objectstore import LocalDiskObjectStore
from eurus_ai.modules import retrieval
from eurus_ai.modules.ingestion import runtime as ingestion_runtime
from eurus_ai.modules.retrieval import querylog, runtime
from eurus_ai.modules.retrieval.types import QueryText, RetrieveRequest

from .conftest import bearer
from .retrieval_eval import QUESTIONS, SECTIONS, handbook_markdown
from .retrieval_kit import Corpus
from .test_ingestion import Kit


@pytest.fixture
async def kit(client, tenants, admin, tmp_path):
    chassis = client.app.state.chassis
    rt = ingestion_runtime.current()
    saved = (chassis.objects, rt.settings, rt.chassis)
    chassis.objects = LocalDiskObjectStore(str(tmp_path), chassis.blocking)
    rt.settings = dataclasses.replace(rt.settings, embed_retry_delays_s=(0.01, 0.01))
    rt.chassis = chassis
    runtime.current().chassis = chassis
    org_key, org_id = await tenants.create()
    assert await chassis.migrator.ensure_ready(org_key)
    yield Kit(chassis, admin, org_key, org_id, tmp_path)
    await querylog.flush()
    chassis.objects, rt.settings, rt.chassis = saved


def person(kit: Kit):
    from eurus_ai.chassis.tenant import TenantContext

    return TenantContext(org_key=kit.org_key, org_id=kit.ctx.org_id, user_id="tester", roles=("Admin",))


async def test_an_uploaded_document_is_found_and_a_deleted_one_never_again(kit, client, signer):
    doc = await kit.upload(handbook_markdown(), title="Staff handbook")
    assert await kit.run() == 1
    headers = bearer(signer.tenant_token(kit.org_key, kit.ctx.org_id, ["DatasetAdmin"]))
    body = {"query": "How many days of annual leave do new employees get?", "datasetIds": [doc["datasetId"]]}
    res = await client.post("/api/v1/search", json=body, headers=headers)
    assert res.status_code == 200, res.text
    first = res.json()["results"][0]
    assert first["documentId"] == doc["documentId"] and first["title"] == "Staff handbook"
    assert first["sectionPath"] == ["Staff handbook", "Annual leave"] and "annual leave" in first["snippet"].lower()
    assert res.json()["datasetAvailability"] == {doc["datasetId"]: "ready"}

    await kit.delete(doc)
    await kit.run()
    res = await client.post("/api/v1/search", json=body, headers=headers)
    assert res.json()["results"] == [] and res.json()["noContextReason"] == "no_ready_documents"


async def test_the_chunk_view_shows_the_overlap_ingestion_recorded(kit):
    """Ingestion's migration 2 (N1): `overlap_chars` comes from what the chunker recorded, so step 9 can drop it."""
    long_section = "## Rules\n\n" + " ".join(
        f"Rule number {i} says that every member of the staff keeps a copy of the handbook at hand." for i in range(120)
    )
    doc = await kit.upload(f"# Policy\n\n{long_section}".encode(), title="Policy")
    await kit.run()
    chunks = await kit.visible(doc)
    assert len(chunks) >= 3
    assert chunks[0]["overlap_chars"] == 0 and all(c["overlap_chars"] > 0 for c in chunks[1:])
    # The repeated text really is the end of the previous chunk.
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        assert prev["content"].endswith(nxt["content"][: nxt["overlap_chars"]].strip())
    r = await retrieval.retrieve(
        person(kit),
        RetrieveRequest(
            dataset_ids=(doc["datasetId"],), query=QueryText("rule number staff handbook"), top_k=32, min_relevance=0.0
        ),
    )
    assert {c.overlap_chars for c in r.contexts} == {c["overlap_chars"] for c in chunks}


async def test_the_evaluation_set_finds_the_right_section(kit):
    """N2: 30 questions over the invented handbook; recall at 8 is printed and must stay at or above 0.9."""
    doc = await kit.upload(handbook_markdown(), title="Staff handbook")
    await kit.run()
    ctx = person(kit)
    hits, ranks = 0, []
    for question, section in QUESTIONS:
        r = await retrieval.retrieve(
            ctx, RetrieveRequest(dataset_ids=(doc["datasetId"],), query=QueryText(question), origin="eval")
        )
        found = [c.section_path[-1] for c in r.contexts]
        rank = found.index(section) + 1 if section in found else None
        ranks.append(rank)
        hits += rank is not None
    recall = hits / len(QUESTIONS)
    print(f"\nretrieval evaluation: recall@8 = {recall:.2f}; ranks = {ranks}")
    assert len(SECTIONS) == 15 and len(QUESTIONS) == 30
    assert recall >= 0.9, ranks


async def test_twenty_thousand_chunks_are_searched_quickly(client, tenants, admin):
    """T21: the exact path over 20,000 visible chunks (1,536 dimensions), 50 searches; p95 under 300 ms."""
    chassis = client.app.state.chassis
    runtime.current().chassis = chassis
    org_key, org_id = await tenants.create()
    assert await chassis.migrator.ensure_ready(org_key)
    corpus = Corpus(chassis, admin, org_key, org_id)
    space = await corpus.space()
    ds = await corpus.dataset()
    t = corpus.t
    words = "leave holiday salary travel badge password pension notice training car office claim policy rule staff"
    await admin.execute(
        f"""WITH d AS (
              INSERT INTO {t("document_index_states")}
                (document_id, dataset_id, title, status, latest_attempt, last_index_version, active_index_version,
                 embedding_space_id, chunk_count)
              SELECT gen_random_uuid(), %s::uuid, 'Doc ' || g, 'indexed', 1, 1, 1, %s::uuid, 200
              FROM generate_series(1, 100) g RETURNING document_id),
            c AS (
              INSERT INTO {t("chunks")} (chunk_id, dataset_id, document_id, index_version, content_version, seq, kind,
                                         content, content_tokens, content_hash, fts_config)
              SELECT gen_random_uuid(), %s::uuid, d.document_id, 1, 1, s, 'text',
                     (string_to_array(%s, ' '))[1 + (s %% 15)] || ' '
                       || (string_to_array(%s, ' '))[1 + ((s / 15) %% 15)] || ' chunk ' || s, 10, 'h', 'english'
              FROM d, generate_series(0, 199) s RETURNING chunk_id)
            INSERT INTO {t("chunk_embeddings")} (chunk_id, embedding_space_id, dataset_id, embedding)
            SELECT c.chunk_id, %s::uuid, %s::uuid,
                   ('[' || array_to_string(ARRAY(SELECT random() - 0.5 FROM generate_series(1, 1536) x
                                                  WHERE c.chunk_id IS NOT NULL), ',') || ']')::halfvec
            FROM c""",
        (ds, space, ds, words, words, space, ds),
    )
    await admin.execute(f"ANALYZE {t('chunks')}, {t('chunk_embeddings')}, {t('document_index_states')}")
    ctx = corpus.ctx
    times = []
    questions = ["annual leave policy", "travel claim", "password rule for staff", "pension notice", "office car"]
    for i in range(50):
        t0 = time.monotonic()
        r = await retrieval.retrieve(
            ctx, RetrieveRequest(dataset_ids=(ds,), query=QueryText(questions[i % 5]), min_relevance=0.0)
        )
        times.append((time.monotonic() - t0) * 1000)
        assert r.contexts and r.diagnostics["groups"][0]["form"] == "exact"
    await querylog.flush()
    p95 = statistics.quantiles(times, n=20)[-1]
    print(f"\nretrieval benchmark (20,000 chunks, exact): p50 {statistics.median(times):.0f} ms, p95 {p95:.0f} ms")
    assert p95 < 300
