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
