import pytest
from conftest import index_document, make_pdf

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.outbox import poll_once
from eurus_ai.modules.ingestion.parse import ParseError, parse
from eurus_ai.modules.ingestion.service import UPLOADED, handle_uploaded

LEAVE = b"# Leave\n\nEmployees get 25 days of annual leave. Unused days carry over for one year.\n"


async def _events(db, tenant, kind):
    async with db.transaction() as conn:
        cur = await conn.execute(
            "SELECT data FROM platform.outbox WHERE org_key = %s AND type = %s", (tenant.org_key, kind)
        )
        return [r["data"] for r in await cur.fetchall()]


async def _chunk_rows(db, tenant, document_id):
    async with db.tenant_tx(tenant.ctx) as conn:
        cur = await conn.execute(
            "SELECT c.seq, c.title, c.heading, c.page_from, e.embedding_model, vector_dims(e.embedding) AS dims "
            "FROM chunks c JOIN chunk_embeddings e USING (chunk_id) WHERE c.document_id = %s ORDER BY c.seq",
            (document_id,),
        )
        return await cur.fetchall()


async def test_a_text_document_is_chunked_embedded_stored_and_announced(db, platform, tenant):
    dataset = str(uuid7())
    doc, applied = await index_document(db, platform, tenant, dataset, "Handbook", "text/markdown", LEAVE)
    assert applied == 1
    rows = await _chunk_rows(db, tenant, doc)
    assert len(rows) == 1 and rows[0]["title"] == "Handbook" and rows[0]["heading"] == "Handbook > Leave"
    assert rows[0]["dims"] == 256 and rows[0]["embedding_model"].startswith("local")
    (event,) = await _events(db, tenant, "eurus.ingestion.document.indexed.v1")
    assert event == {"datasetId": dataset, "documentId": doc, "chunkCount": 1, "status": "indexed"}


async def test_a_pdf_keeps_its_page_numbers(db, platform, tenant):
    pdf = make_pdf(["Apples are red and grow on trees.", "Oranges are orange and grow in warm places."])
    doc, _ = await index_document(db, platform, tenant, str(uuid7()), "Fruit", "application/pdf", pdf)
    rows = await _chunk_rows(db, tenant, doc)
    assert [(r["seq"], r["page_from"]) for r in rows] == [(0, 1), (1, 2)]


async def test_reprocessing_the_same_event_leaves_one_set_of_chunks(db, platform, tenant):
    dataset = str(uuid7())
    doc, _ = await index_document(db, platform, tenant, dataset, "Handbook", "text/markdown", LEAVE)
    async with db.transaction() as conn:  # replay: forget that the event was handled
        await conn.execute(
            "DELETE FROM platform.inbox WHERE consumer = 'ingestion' AND event_id IN "
            "(SELECT id FROM platform.outbox WHERE org_key = %s)",
            (tenant.org_key,),
        )
    assert await poll_once(db, "ingestion", [UPLOADED], handle_uploaded) >= 1
    assert len(await _chunk_rows(db, tenant, doc)) == 1


async def test_an_event_is_applied_once(db, platform, tenant):
    await index_document(db, platform, tenant, str(uuid7()), "Handbook", "text/markdown", LEAVE)
    assert await poll_once(db, "ingestion", [UPLOADED], handle_uploaded) == 0


async def test_a_corrupt_pdf_fails_with_a_parse_error_code(db, platform, tenant):
    doc, applied = await index_document(db, platform, tenant, str(uuid7()), "Broken", "application/pdf", b"not a pdf")
    assert applied == 1  # the failure is an outcome, recorded, not retried forever
    (event,) = await _events(db, tenant, "eurus.ingestion.document.failed.v1")
    assert (event["documentId"], event["errorCode"], event["step"]) == (doc, "EUR-ING-1002", "parse")


async def test_an_empty_document_and_a_missing_file_fail_with_their_own_codes(db, platform, tenant):
    await index_document(db, platform, tenant, str(uuid7()), "Empty", "text/plain", b"   \n  ")
    await index_document(
        db, platform, tenant, str(uuid7()), "Gone", "text/plain", b"", key_override=f"t-{tenant.org_key}/nope/nothing"
    )
    await index_document(
        db, platform, tenant, str(uuid7()), "Escape", "text/plain", b"", key_override="../../etc/passwd"
    )
    codes = sorted((e["errorCode"], e["step"]) for e in await _events(db, tenant, "eurus.ingestion.document.failed.v1"))
    assert codes == [("EUR-ING-1001", "fetch"), ("EUR-ING-1001", "fetch"), ("EUR-ING-1003", "parse")]


def test_parse_rejects_unknown_types_and_reads_text():
    with pytest.raises(ParseError):
        parse("image/png", b"x")
    assert parse("text/plain", b"hello\x00 world")[0].text == "hello world"


async def test_a_document_of_one_unbroken_line_is_indexed_not_retried_forever(db, platform, tenant):
    doc, _ = await index_document(db, platform, tenant, str(uuid7()), "Blob", "text/plain", ("あ" * 200_000).encode())
    assert len(await _chunk_rows(db, tenant, doc)) > 20
    assert await _events(db, tenant, "eurus.ingestion.document.failed.v1") == []


async def test_a_document_over_the_chunk_budget_fails_with_its_own_code(db, platform, tenant, monkeypatch):
    monkeypatch.setattr("eurus_ai.modules.ingestion.service.MAX_CHUNKS", 3)
    text = "\n\n".join(f"# Part {i}\n\nSome words about part {i} of this document." for i in range(10))
    await index_document(db, platform, tenant, str(uuid7()), "Big", "text/markdown", text.encode())
    (event,) = await _events(db, tenant, "eurus.ingestion.document.failed.v1")
    assert (event["errorCode"], event["step"]) == ("EUR-ING-1006", "chunk")


async def test_a_file_of_another_tenant_cannot_be_indexed_into_this_one(db, platform, make_tenant):
    a, b = make_tenant(), make_tenant()
    dataset = str(uuid7())
    secret = platform.objects / f"t-{b.org_key}/{dataset}/secret"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_bytes(b"B's private text about salaries.")
    await index_document(
        db, platform, a, dataset, "Stolen", "text/plain", b"", key_override=f"t-{b.org_key}/{dataset}/secret"
    )
    (event,) = await _events(db, a, "eurus.ingestion.document.failed.v1")
    assert event["errorCode"] == "EUR-ING-1001"


async def test_a_malformed_event_is_retried_a_few_times_then_dead_lettered_without_blocking_others(
    db, platform, tenant
):
    from eurus_ai.chassis.outbox import MAX_ATTEMPTS, publish
    from eurus_ai.modules.ingestion.service import on_dead

    poison_subject = f"{tenant.org_key}/document/poison"
    async with db.transaction() as conn:  # the poison event is older than the good one, so it is polled first
        await publish(
            conn,
            org_key=tenant.org_key,
            type=UPLOADED,
            subject=poison_subject,
            data={"datasetId": str(uuid7()), "documentId": "not-a-uuid", "contentVersion": 1},
        )
    good, _ = await index_document(db, platform, tenant, str(uuid7()), "Good", "text/markdown", LEAVE)
    assert len(await _chunk_rows(db, tenant, good)) == 1, "a failing event ahead of it does not block a good one"

    for _ in range(MAX_ATTEMPTS + 2):
        await poll_once(db, "ingestion", [UPLOADED], handle_uploaded, on_dead=on_dead)

    async with db.transaction() as conn:
        cur = await conn.execute(
            "SELECT f.attempts, (SELECT count(*) FROM platform.inbox i "
            "WHERE i.event_id = o.id AND i.consumer = 'ingestion') AS dead "
            "FROM platform.outbox_failures f JOIN platform.outbox o ON o.id = f.event_id WHERE o.subject = %s",
            (poison_subject,),
        )
        row = await cur.fetchone()
    assert row["attempts"] == MAX_ATTEMPTS, "retried exactly the limit, then stopped"
    assert row["dead"] == 1, "marked handled so it never loops again"
    assert await poll_once(db, "ingestion", [UPLOADED], handle_uploaded, on_dead=on_dead) == 0
