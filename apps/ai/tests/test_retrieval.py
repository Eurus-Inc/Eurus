from conftest import index_document

from eurus_ai.chassis.ids import uuid7
from eurus_ai.modules.retrieval import fuse, retrieve

LEAVE = b"# Leave\n\nEmployees get 25 days of annual leave each year. Unused leave carries over.\n"
TRAVEL = b"# Travel\n\nFlights over six hours may be booked in business class with manager approval.\n"
IT = b"# IT\n\nPasswords must be rotated every ninety days and use a hardware security key.\n"


async def _seed(db, platform, tenant, dataset):
    ids = {}
    for name, body in (("leave", LEAVE), ("travel", TRAVEL), ("it", IT)):
        ids[name], _ = await index_document(db, platform, tenant, dataset, name, "text/markdown", body)
    return ids


async def test_the_best_matching_document_comes_first(db, platform, tenant):
    dataset = str(uuid7())
    ids = await _seed(db, platform, tenant, dataset)
    for question, expected in (
        ("How many days of annual leave do I get?", "leave"),
        ("Can I fly business class?", "travel"),
        ("How often must I change my password?", "it"),
    ):
        results = await retrieve(tenant.ctx, question, [dataset])
        assert results and results[0].document_id == ids[expected], question


async def test_only_the_requested_datasets_are_searched(db, platform, tenant):
    d1, d2 = str(uuid7()), str(uuid7())
    await index_document(db, platform, tenant, d1, "leave", "text/markdown", LEAVE)
    await index_document(db, platform, tenant, d2, "travel", "text/markdown", TRAVEL)
    got = await retrieve(tenant.ctx, "annual leave business class", [d2])
    assert {c.dataset_id for c in got} == {d2}


async def test_another_tenant_never_sees_chunks_even_with_the_right_dataset_id(db, platform, make_tenant):
    a, b = make_tenant(), make_tenant()
    dataset = str(uuid7())
    await index_document(db, platform, a, dataset, "leave", "text/markdown", LEAVE)
    assert await retrieve(a.ctx, "annual leave", [dataset])
    assert await retrieve(b.ctx, "annual leave", [dataset]) == []


async def test_empty_input_and_empty_datasets_return_nothing(db, tenant):
    assert await retrieve(tenant.ctx, "anything", []) == []
    assert await retrieve(tenant.ctx, "   ", [str(uuid7())]) == []
    assert await retrieve(tenant.ctx, "anything", [str(uuid7())]) == []


def test_rank_fusion_rewards_agreement_between_channels():
    scores = fuse({"dense": ["a", "b", "c"], "lexical": ["b", "a", "d"]})
    assert scores["a"] == scores["b"] > scores["c"] and scores["c"] > 0 and scores["d"] > 0
    weighted = fuse({"dense": ["a"], "lexical": ["b"]}, weights={"dense": 2.0, "lexical": 1.0})
    assert weighted["a"] == 2 * weighted["b"]
