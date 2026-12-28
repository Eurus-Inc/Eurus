"""Retrieval on the real database (step 8 design, tests T1-T22, plus N1 and N2).

Each test gets a throw-away tenant whose AI tables are migrated, and writes ingestion's rows directly through
`retrieval_kit.Corpus` (the same tables and columns ingestion writes; vectors from the offline `local` embedder). The
search runs through the real route or the real `retrieve()`, on real PostgreSQL with pgvector: nothing is mocked except
where a test must force a failure (a gateway outage, a slow statement), and then only that one call.
"""

import asyncio
import dataclasses
import random
import time

import psycopg
import pytest

from eurus_ai.chassis.errors import Problem
from eurus_ai.chassis.ids import uuid7
from eurus_ai.modules import gateway, retrieval
from eurus_ai.modules.retrieval import querylog, runtime, statement
from eurus_ai.modules.retrieval.types import QueryText, RetrieveRequest

from .conftest import REPO, bearer
from .retrieval_kit import Corpus

LEAVE = [
    "New employees receive twenty days of annual leave in their first year of employment.",
    "Sick leave is paid for up to ten days each year and needs a note after three days.",
    "The office is open from eight in the morning until six in the evening on weekdays.",
    "Travel expenses are paid back within thirty days when the receipts are attached.",
]


@pytest.fixture
async def corpus(client, tenants, admin):
    chassis = client.app.state.chassis
    rt = runtime.current()
    saved = (rt.settings, rt.chassis, rt.policy)
    rt.chassis = chassis
    org_key, org_id = await tenants.create()
    assert await chassis.migrator.ensure_ready(org_key)
    yield Corpus(chassis, admin, org_key, org_id)
    await querylog.flush()  # no background log write may outlive the tenant's schema
    rt.settings, rt.chassis, rt.policy = saved


def settings(**changes):
    rt = runtime.current()
    rt.settings = dataclasses.replace(rt.settings, **changes)


async def search(corpus: Corpus, datasets, question: str, **kw):
    return await retrieval.retrieve(
        corpus.ctx, RetrieveRequest(dataset_ids=tuple(datasets), query=QueryText(question), **kw)
    )


async def leave_corpus(corpus: Corpus):
    ds = await corpus.dataset()
    doc = await corpus.document(ds, LEAVE, title="Handbook")
    return ds, doc


# ------------------------------------------------------------------------------------------------ the happy path


async def test_the_best_chunk_comes_first_with_a_score_and_both_channels(corpus):
    ds, doc = await leave_corpus(corpus)
    r = await search(corpus, [ds], "how many days of annual leave do new employees get")
    assert r.no_context_reason is None and r.contexts
    top = r.contexts[0]
    assert top.chunk_id == doc.chunk_ids[0] and top.text == LEAVE[0]
    assert top.channels == ("vector", "lexical") and top.rank == 1
    assert 0 < top.score <= 1 and top.score == pytest.approx(top.scores.similarity, abs=1e-6)
    assert [c.score for c in r.contexts] == sorted((c.score for c in r.contexts), reverse=True)
    assert r.dataset_availability == {ds: retrieval.Availability.READY}
    assert r.reranked is False and r.degraded == ()
    assert top.title == "Handbook" and top.heading == "Handbook > Part 0" and top.seq == 0


# ------------------------------------------------------------------------------------------ T1: the route's contract


def admin_token(signer, corpus: Corpus, roles=("Admin",)) -> dict:
    return bearer(signer.tenant_token(corpus.org_key, corpus.org_id, list(roles)))


async def test_the_route_answers_in_the_contract_shape(client, signer, corpus):
    import yaml

    ds, doc = await leave_corpus(corpus)
    res = await client.post(
        "/api/v1/search",
        json={"query": "annual leave for new employees", "datasetIds": [ds], "include": {"diagnostics": True}},
        headers=admin_token(signer, corpus),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    spec = yaml.safe_load((REPO / "contracts/openapi/ai.yaml").read_text())
    op = spec["paths"]["/api/v1/search"]["post"]
    top = op["responses"]["200"]["content"]["application/json"]["schema"]
    assert set(top["required"]) <= set(body) <= set(top["properties"])
    item = spec["components"]["schemas"]["SearchResult"]
    first = body["results"][0]
    assert set(item["required"]) <= set(first) <= set(item["properties"])
    assert first["chunkId"] == doc.chunk_ids[0] and first["documentVersion"] == 1 and first["pages"] is None
    assert (
        len(first["snippet"]) <= 300
        and "text" not in first
        and set(first["scores"])
        == {
            "similarity",
            "denseRank",
            "lexicalRank",
            "lexRank",
            "rrf",
        }
    )
    assert body["page"] == {"nextCursor": None, "limit": 8} and body["reranked"] is False
    assert body["datasetAvailability"] == {ds: "ready"} and body["diagnostics"]["groups"][0]["form"] == "exact"
    with_text = await client.post(
        "/api/v1/search",
        json={"query": "annual leave", "datasetIds": [ds], "include": {"text": True}, "topK": 1},
        headers=admin_token(signer, corpus),
    )
    assert with_text.json()["results"][0]["text"] == LEAVE[0] and "diagnostics" not in with_text.json()


@pytest.mark.parametrize(
    ("patch", "status", "code"),
    [
        ({"query": ""}, 422, "EUR-RET-4221"),
        ({"query": "   "}, 422, "EUR-RET-4221"),
        ({"query": "x" * 4001}, 422, "EUR-RET-4221"),
        ({"query": "a\u0000b"}, 422, "EUR-RET-4221"),
        ({"query": 42}, 422, "EUR-RET-4221"),
        ({"strategy": "graph"}, 422, "EUR-RET-4222"),
        ({"strategy": "custom"}, 422, "EUR-RET-4222"),
        ({"rerank": True}, 422, "EUR-RET-4222"),
        ({"filters": {"tags": ["x"]}}, 422, "EUR-RET-4223"),
        ({"filters": {"documentIds": ["not-a-uuid"]}}, 422, "EUR-RET-4223"),
        ({"filters": {"documentIds": []}}, 422, "EUR-RET-4223"),
        ({"rerank": 0}, 400, "EUR-API-0400"),
        ({"rerank": "yes"}, 400, "EUR-API-0400"),
        ({"filters": {"documentIds": [uuid7() for _ in range(101)]}}, 422, "EUR-RET-4223"),
        ({"datasetIds": []}, 400, "EUR-API-0400"),
        ({"datasetIds": [uuid7() for _ in range(21)]}, 400, "EUR-API-0400"),
        ({"datasetIds": ["nope"]}, 400, "EUR-API-0400"),
        ({"topK": 0}, 400, "EUR-API-0400"),
        ({"topK": 33}, 400, "EUR-API-0400"),
        ({"topK": "8"}, 400, "EUR-API-0400"),
        ({"minRelevance": 1.5}, 400, "EUR-API-0400"),
        ({"include": {"html": True}}, 400, "EUR-API-0400"),
        ({"tenant": "other"}, 400, "EUR-API-0400"),
        ({"embeddingModel": "x"}, 400, "EUR-API-0400"),
    ],
)
async def test_every_limit_is_refused_with_its_code_before_any_work(
    client, signer, corpus, monkeypatch, patch, status, code
):
    calls = []
    real = gateway.embed

    async def counting(req):
        calls.append(req)
        return await real(req)

    monkeypatch.setattr(gateway, "embed", counting)
    body = {"query": "annual leave", "datasetIds": [uuid7()], **patch}
    res = await client.post("/api/v1/search", json=body, headers=admin_token(signer, corpus))
    assert res.status_code == status, res.text
    assert res.headers["content-type"].startswith("application/problem+json") and res.json()["code"] == code
    assert calls == [], "refused before any model call"


@pytest.mark.parametrize(
    ("roles", "status"),
    [
        (("OrgAdmin",), 200),
        (("Admin",), 200),
        (("DatasetAdmin",), 200),
        (("Builder",), 200),
        (("User",), 403),
        (("ExternalUser",), 403),
        (("Auditor",), 403),
        (("LiveAgent",), 403),
    ],
)
async def test_only_dataset_managers_and_builders_may_search(client, signer, corpus, roles, status):
    res = await client.post(
        "/api/v1/search", json={"query": "leave", "datasetIds": [uuid7()]}, headers=admin_token(signer, corpus, roles)
    )
    assert res.status_code == status, res.text


async def test_no_token_or_a_platform_token_is_refused(client, signer):
    assert (await client.post("/api/v1/search", json={"query": "x", "datasetIds": [uuid7()]})).status_code == 401
    res = await client.post(
        "/api/v1/search", json={"query": "x", "datasetIds": [uuid7()]}, headers=bearer(signer.platform_token())
    )
    assert res.status_code == 403


def test_every_retrieval_route_is_in_the_contract():
    import yaml

    spec = yaml.safe_load((REPO / "contracts/openapi/ai.yaml").read_text())
    routes = {(r.path, m.lower()) for r in retrieval.router.routes for m in r.methods}
    declared = {(p, m) for p, ops in spec["paths"].items() for m in ops if p.startswith("/api/v1/search")}
    assert routes == declared == {("/api/v1/search", "post")}


# ---------------------------------------------------------------------------------- T2, T3: tenants and scope


async def test_another_tenant_with_the_same_ids_and_text_sees_only_its_own(corpus, client, tenants, admin):
    ds, doc = await leave_corpus(corpus)
    other_key, other_id = await tenants.create()
    assert await client.app.state.chassis.migrator.ensure_ready(other_key)
    other = Corpus(client.app.state.chassis, admin, other_key, other_id)
    await other.space()
    await admin.execute(
        f"INSERT INTO {other.t('dataset_embedding_spaces')} (dataset_id, embedding_space_id) VALUES (%s, %s)",
        (ds, other.spaces["local/hash-bow@1536"]["id"]),
    )
    theirs = await other.document(ds, ["Their own annual leave rule for new employees."], title="Theirs")
    mine = await search(corpus, [ds], "annual leave new employees")
    their_result = await search(other, [ds], "annual leave new employees")
    assert {c.document_id for c in mine.contexts} == {doc.document_id}
    assert {c.document_id for c in their_result.contexts} == {theirs.document_id}


async def test_randomised_scope_never_returns_a_chunk_outside_the_request(corpus):
    rng = random.Random(8)
    words = "leave holiday salary travel badge password pension notice training car office claim".split()
    datasets = [await corpus.dataset() for _ in range(6)]
    docs = []
    for i in range(40):
        texts = [" ".join(rng.sample(words, 4)) + f" item {i} {j}" for j in range(3)]
        docs.append(await corpus.document(datasets[i % 6], texts, title=f"Doc {i}"))
    for _ in range(100):
        chosen = rng.sample(datasets, rng.randint(1, 3))
        in_scope = [d for d in docs if d.dataset_id in chosen]
        narrowed = rng.random() < 0.4 and in_scope
        doc_ids = tuple(d.document_id for d in rng.sample(in_scope, min(len(in_scope), 3))) if narrowed else None
        question = " ".join(rng.sample(words, 2))
        r = await search(corpus, chosen, question, top_k=32, min_relevance=0.0, document_ids=doc_ids)
        for c in r.contexts:
            assert c.dataset_id in chosen
            if doc_ids:
                assert c.document_id in doc_ids
        assert set(r.dataset_availability) == set(chosen)


async def test_a_scope_policy_can_only_narrow_the_request(corpus):
    ds, _ = await leave_corpus(corpus)
    other = await corpus.dataset()
    await corpus.document(other, ["Annual leave in a dataset nobody asked for."], title="Other")

    class Widening:
        def allowed(self, ctx, requested):
            return (*requested, other)

    class Narrowing:
        def allowed(self, ctx, requested):
            return ()

    runtime.current().policy = Widening()
    r = await search(corpus, [ds], "annual leave", min_relevance=0.0)
    assert r.contexts and {c.dataset_id for c in r.contexts} == {ds} and set(r.dataset_availability) == {ds}
    runtime.current().policy = Narrowing()
    r = await search(corpus, [ds], "annual leave")
    assert r.contexts == () and r.no_context_reason == "no_ready_documents" and r.dataset_availability == {ds: "empty"}


async def test_duplicate_and_unknown_dataset_ids(corpus):
    ds, _ = await leave_corpus(corpus)
    unknown = uuid7()
    r = await search(corpus, [ds, ds, unknown], "annual leave")
    assert r.dataset_availability == {ds: "ready", unknown: "empty"} and r.contexts


# ---------------------------------------------------------------------------------- T4-T6: what is visible


async def test_a_deleted_document_is_never_found_again(corpus):
    ds, doc = await leave_corpus(corpus)
    assert (await search(corpus, [ds], "annual leave")).contexts
    await corpus.delete(doc)
    r = await search(corpus, [ds], "annual leave", min_relevance=0.0)
    assert r.contexts == () and r.no_context_reason == "no_ready_documents"


async def test_only_the_active_version_is_searched_and_a_reindex_keeps_it_visible(corpus):
    ds = await corpus.dataset()
    doc = await corpus.document(ds, ["The old rule: annual leave is fifteen days."], title="Policy")
    # A version being written (rows exist, pointer not moved) is never visible, and the document stays searchable on
    # its active version while it is re-indexed (status indexing).
    await corpus.add_version(doc, ["The new rule: annual leave is twenty days."], 2)
    await corpus.set_state(doc, status="indexing", active=1)
    r = await search(corpus, [ds], "annual leave rule days", min_relevance=0.0)
    assert [c.text for c in r.contexts] == ["The old rule: annual leave is fifteen days."]
    assert r.dataset_availability == {ds: "partially_ready"}
    await corpus.set_state(doc, status="indexed", active=2)
    r = await search(corpus, [ds], "annual leave rule days", min_relevance=0.0)
    assert [(c.text, c.index_version) for c in r.contexts] == [("The new rule: annual leave is twenty days.", 2)]


async def test_failed_indexing_and_never_indexed_documents_are_not_searched(corpus):
    ds = await corpus.dataset()
    doc = await corpus.document(ds, ["Annual leave text that failed."], status="failed", active=False)
    r = await search(corpus, [ds], "annual leave")
    assert r.contexts == () and r.no_context_reason == "no_ready_documents"
    assert r.dataset_availability == {ds: "empty"}
    await corpus.set_state(doc, status="indexing", active=None)
    r = await search(corpus, [ds], "annual leave")
    assert r.dataset_availability == {ds: "indexing"} and r.no_context_reason == "no_ready_documents"


# ------------------------------------------------------------------------------- T7, T11, T14: embedding spaces


async def test_the_question_is_compared_only_with_vectors_of_the_datasets_space(corpus):
    ds, doc = await leave_corpus(corpus)
    # The same chunk also has a vector in another space of the same size that would match the question perfectly.
    other = await corpus.space("other/model@1536")
    from eurus_ai.modules.gateway.adapters.local import embed_text
    from eurus_ai.modules.retrieval.query_embed import to_halfvec_text

    await corpus.admin.execute(
        f"INSERT INTO {corpus.t('chunk_embeddings')} (chunk_id, embedding_space_id, dataset_id, embedding)"
        " VALUES (%s, %s, %s, %s::halfvec)",
        (doc.chunk_ids[2], other, ds, to_halfvec_text(embed_text("annual leave employees", 1536))),
    )
    r = await search(corpus, [ds], "annual leave employees", top_k=4, min_relevance=0.0)
    office = (
        next(c for c in r.contexts if c.chunk_id == doc.chunk_ids[2])
        if any(c.chunk_id == doc.chunk_ids[2] for c in r.contexts)
        else None
    )
    assert office is None or office.score < 0.5, "never scored with the other space's vector"
    assert r.contexts[0].chunk_id == doc.chunk_ids[0]


async def test_nothing_searchable_makes_no_model_call(corpus, monkeypatch):
    calls = []

    async def never(req):
        calls.append(req)
        raise AssertionError("no embedding call expected")

    monkeypatch.setattr(gateway, "embed", never)
    empty = await corpus.dataset()
    r = await search(corpus, [empty, uuid7()], "annual leave")
    assert r.no_context_reason == "no_ready_documents" and r.contexts == () and calls == []


async def test_a_space_without_a_route_is_skipped_and_reported(corpus):
    ds, _ = await leave_corpus(corpus)
    await corpus.space("retired/model@1536")
    lost = await corpus.dataset("retired/model@1536")
    await corpus.document(lost, ["Annual leave in the lost space."], key="retired/model@1536")
    r = await search(corpus, [ds, lost], "annual leave")
    assert r.contexts and all(c.dataset_id == ds for c in r.contexts)
    assert r.dataset_availability == {ds: "ready", lost: "embedding_unavailable"}
    assert r.degraded == (f"space_unavailable:{corpus.spaces['retired/model@1536']['id']}",)
    with pytest.raises(Problem) as err:
        await search(corpus, [lost], "annual leave")
    assert err.value.status == 503 and err.value.code == "EUR-RET-0503" and err.value.retry_after_seconds is None


async def test_a_retryable_gateway_failure_answers_503_with_retry_after(corpus, client, signer, monkeypatch):
    ds, _ = await leave_corpus(corpus)

    async def down(req):
        raise gateway.GatewayError("EUR-LLM-0006", "rate limited", retry_after_seconds=7)

    monkeypatch.setattr(gateway, "embed", down)
    res = await client.post(
        "/api/v1/search", json={"query": "annual leave", "datasetIds": [ds]}, headers=admin_token(signer, corpus)
    )
    assert res.status_code == 503 and res.json()["code"] == "EUR-RET-0503" and res.headers["retry-after"] == "7"


@pytest.mark.parametrize("bad", ["wrong_size", "nan", "zero", "wrong_space"])
async def test_an_unusable_query_vector_counts_as_unavailable(corpus, monkeypatch, bad):
    ds, _ = await leave_corpus(corpus)
    real = gateway.embed

    async def broken(req):
        res = await real(req)
        v = list(res.vectors[0])
        space = res.vector_space_id
        if bad == "wrong_size":
            v = v[:-1]
        elif bad == "nan":
            v[3] = float("nan")
        elif bad == "zero":
            v = [0.0] * len(v)
        else:
            space = "local/other@1536"
        return dataclasses.replace(res, vectors=(tuple(v),), vector_space_id=space)

    monkeypatch.setattr(gateway, "embed", broken)
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave")
    assert err.value.code == "EUR-RET-0503"


# --------------------------------------------------------------------------------------------- T8, T9: words


async def test_keyword_search_handles_stop_words_phrases_or_minus_codes_and_configs(corpus):
    ds = await corpus.dataset()
    doc = await corpus.document(
        ds,
        [
            "Policy HR-POL-12 sets the annual leave days.",
            "Leave days are counted per calendar year.",
            "The parking garage opens at seven.",
            "Badges open the parking garage and the main entrance.",
        ],
        title="Rules",
    )
    simple = await corpus.document(ds, ["Dagen verlof per jaar: twintig."], title="Regels", fts="simple")

    async def lexical_ids(q: str, **kw):
        r = await search(corpus, [ds], q, top_k=8, min_relevance=0.0, **kw)
        # In the lexical channel's own order (the final list is ordered by score).
        hits = sorted((c for c in r.contexts if "lexical" in c.channels), key=lambda c: c.scores.lexical_rank)
        return [c.chunk_id for c in hits], r

    ids, r = await lexical_ids("what are the leave days")
    assert set(ids) == {doc.chunk_ids[0], doc.chunk_ids[1]}, "stop words are ignored by the strict pass"
    assert r.diagnostics["groups"][0]["lexical"]["strict"] == 2
    ids, r = await lexical_ids('"parking garage" -badges')
    lex = r.diagnostics["groups"][0]["lexical"]
    assert lex["strict"] == 1 and ids[0] == doc.chunk_ids[2], "a quoted phrase, minus a word: one strict hit"
    # Fewer than 10 strict hits, so the relaxed "any word" pass added the badge chunk, ranked after the strict one.
    assert doc.chunk_ids[3] in ids[1:]
    ids, _ = await lexical_ids("entrance or calendar")
    assert set(ids) == {doc.chunk_ids[1], doc.chunk_ids[3]}
    ids, _ = await lexical_ids("HR-POL-12")
    assert ids[0] == doc.chunk_ids[0], "a policy code"
    ids, _ = await lexical_ids("verlof jaar")
    assert ids == [simple.chunk_ids[0]], "a chunk with the simple configuration is matched with the simple query"


async def test_the_relaxed_pass_runs_only_when_the_strict_pass_finds_too_little(corpus):
    ds = await corpus.dataset()
    await corpus.document(ds, [f"Annual leave rule {i} applies to staff." for i in range(12)], title="Many")
    await corpus.document(ds, ["Holiday pay is separate.", "Leave of absence is unpaid."], title="Other")
    # 12 strict hits: the relaxed pass must not run, although "leave" alone would find one more chunk.
    strict = await search(corpus, [ds], "annual leave staff", min_relevance=0.0)
    assert strict.diagnostics["groups"][0]["lexical"] == {"n": 12, "strict": 12, "relaxed": 0}
    relaxed = await search(corpus, [ds], "holiday leave unicorn", min_relevance=0.0)
    lex = relaxed.diagnostics["groups"][0]["lexical"]
    assert lex["strict"] == 0 and lex["relaxed"] == 14, "any word: holiday or leave"


@pytest.mark.parametrize(
    "question",
    [
        "'); DROP TABLE chunks; --",
        "leave & | ! <-> :* \\ ( ) '",
        "!" * 4000,
        "what is this",
        "annual \u0000",
        "年次有給休暇 annual leave",
        '"unterminated phrase',
        "-leave -days",
    ],
)
async def test_hostile_or_odd_questions_never_break_the_search(corpus, question):
    ds, _ = await leave_corpus(corpus)
    try:
        r = await search(corpus, [ds], question)
    except Problem as p:
        assert p.code == "EUR-RET-4221" and "\u0000" in question
        return
    assert r.no_context_reason in (None, "no_candidates", "below_threshold")
    assert (await corpus.rows(f"SELECT count(*) AS n FROM {corpus.t('chunks')}"))[0]["n"] == 4


# ------------------------------------------------------------------------------- T10, T12, T13: score and reasons


async def test_the_same_search_twice_gives_the_same_list_with_falling_scores(corpus):
    ds = await corpus.dataset()
    for i in range(5):
        await corpus.document(ds, [f"Leave rule {i}: annual leave {j} days." for j in range(4)], title=f"P{i}")
    a = await search(corpus, [ds], "annual leave days", top_k=20, min_relevance=0.0)
    b = await search(corpus, [ds], "annual leave days", top_k=20, min_relevance=0.0)
    assert [c.chunk_id for c in a.contexts] == [c.chunk_id for c in b.contexts] and len(a.contexts) == 20
    assert all(0.0 <= c.score <= 1.0 for c in a.contexts)
    assert [c.score for c in a.contexts] == sorted((c.score for c in a.contexts), reverse=True)
    assert [c.rank for c in a.contexts] == list(range(1, 21))
    per_doc: dict[str, int] = {}
    for c in a.contexts:
        per_doc[c.document_id] = per_doc.get(c.document_id, 0) + 1
    assert max(per_doc.values()) == 4, "the soft cap: 5 documents, 4 each fill 20 slots"


async def test_min_relevance_one_gives_below_threshold(corpus):
    ds, _ = await leave_corpus(corpus)
    r = await search(corpus, [ds], "annual leave", min_relevance=1.0)
    assert r.contexts == () and r.no_context_reason == "below_threshold" and r.min_relevance == 1.0


async def test_a_question_sharing_nothing_finds_no_candidates(corpus):
    ds, _ = await leave_corpus(corpus)
    r = await search(corpus, [ds], "zyxwv qqqq")
    assert r.contexts == () and r.no_context_reason == "no_candidates"


async def test_the_space_floor_is_used_unless_the_request_sets_one(corpus):
    ds, _ = await leave_corpus(corpus)
    r = await search(corpus, [ds], "annual leave")
    assert r.min_relevance == pytest.approx(0.08) and r.diagnostics["minRelevanceSource"] == "space"
    assert all(c.score >= 0.08 for c in r.contexts)
    r = await search(corpus, [ds], "annual leave", min_relevance=0.0)
    assert r.diagnostics["minRelevanceSource"] == "request" and len(r.contexts) >= 1


# --------------------------------------------------------------------------------------------- T16: deadlines


async def test_a_slow_embedding_ends_in_504_before_the_deadline(corpus, monkeypatch):
    ds, _ = await leave_corpus(corpus)

    async def slow(req):
        await asyncio.sleep(5)

    monkeypatch.setattr(gateway, "embed", slow)
    t0 = time.monotonic()
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave", deadline=retrieval.Deadline.after_ms(300))
    assert err.value.status == 504 and err.value.code == "EUR-RET-5041"
    assert time.monotonic() - t0 < 1.0


async def test_the_embedding_cap_skips_a_slow_space_when_time_is_left(corpus, monkeypatch):
    ds, _ = await leave_corpus(corpus)
    settings(embed_timeout_ms=100)

    async def slow(req):
        await asyncio.sleep(5)

    monkeypatch.setattr(gateway, "embed", slow)
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave")
    assert err.value.code == "EUR-RET-0503" and err.value.retry_after_seconds == 5


async def test_a_slow_statement_is_cancelled_by_postgresql_and_ends_in_504(corpus, monkeypatch):
    ds, _ = await leave_corpus(corpus)
    real = statement.build

    def sleeping(*a, **kw):
        plan = real(*a, **kw)
        return dataclasses.replace(plan, query=psycopg.sql.SQL("SELECT pg_sleep(5)"), params={})

    monkeypatch.setattr(statement, "build", sleeping)
    t0 = time.monotonic()
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave", deadline=retrieval.Deadline.after_ms(400))
    assert err.value.code == "EUR-RET-5041" and time.monotonic() - t0 < 1.0
    settings(statement_timeout_ms=100)
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave")
    assert err.value.code == "EUR-RET-5041", "the statement's own cap"


# ------------------------------------------------------------------------------------ T18: the vector index


async def test_the_hnsw_form_uses_the_index_and_finds_what_the_exact_form_finds(corpus):
    """25,000 random 64-dimension vectors in a test space, two datasets (a selective filter: one has a fifth)."""
    key = "test/random@64"
    await corpus.space(key, dims=64, floors=(0.0, 0.0), status="building")
    big, small = await corpus.dataset(key), await corpus.dataset(key)
    t = corpus.t
    await corpus.admin.execute("SELECT setseed(0.18)")  # the same random vectors on every run
    await corpus.admin.execute(
        f"""WITH d AS (
              INSERT INTO {t("document_index_states")}
                (document_id, dataset_id, title, status, latest_attempt, last_index_version, active_index_version,
                 embedding_space_id, chunk_count)
              SELECT gen_random_uuid(), CASE WHEN g %% 5 = 0 THEN %s::uuid ELSE %s::uuid END, 'R' || g, 'indexed', 1,
                     1, 1, %s::uuid, 500
              FROM generate_series(1, 50) g RETURNING document_id, dataset_id),
            c AS (
              INSERT INTO {t("chunks")} (chunk_id, dataset_id, document_id, index_version, content_version, seq, kind,
                                         content, content_tokens, content_hash)
              SELECT gen_random_uuid(), d.dataset_id, d.document_id, 1, 1, s, 'text', 'random chunk ' || s, 3, 'h'
              FROM d, generate_series(0, 499) s RETURNING chunk_id, dataset_id)
            INSERT INTO {t("chunk_embeddings")} (chunk_id, embedding_space_id, dataset_id, embedding)
            SELECT c.chunk_id, %s::uuid, c.dataset_id,
                   ('[' || array_to_string(ARRAY(SELECT random() - 0.5 FROM generate_series(1, 64) x
                                                  WHERE c.chunk_id IS NOT NULL), ',') || ']')::halfvec
            FROM c""",
        (small, big, corpus.spaces[key]["id"], corpus.spaces[key]["id"]),
    )
    await corpus.build_index(key)
    await corpus.admin.execute(f"ANALYZE {t('chunks')}, {t('chunk_embeddings')}, {t('document_index_states')}")
    [ds_row] = await corpus.rows(f"SELECT * FROM {t('v_retrieval_datasets_v1')} WHERE dataset_id = %s", small)
    assert ds_row["ann_ready"] and ds_row["visible_chunks"] == 5000
    from eurus_ai.modules.retrieval.scope import resolve

    async with corpus.chassis.db.tenant_tx(corpus.ctx) as tx:
        scope = await resolve(tx, [small], [small])
    [g] = scope.groups
    rng = random.Random(18)
    overlaps = []
    for _ in range(5):
        vec = "[" + ",".join(f"{rng.random() - 0.5:.4f}" for _ in range(64)) + "]"
        plans = {
            form: statement.build(
                g,
                vector_text=vec,
                question="random",
                relaxed=None,
                document_ids=None,
                mode="semantic",
                k=50,
                relax_below=10,
                form=form,
            )
            for form in ("ann", "exact")
        }
        found = {}
        async with corpus.chassis.db.tenant_tx(corpus.ctx) as tx:
            await statement.set_limits(
                tx, statement_timeout_ms=5000, ef_search=100, iterative_scan="relaxed_order", max_scan_tuples=20000
            )
            for form, plan in plans.items():
                found[form] = {r["chunk_id"] for r in await statement.run(tx, plan) if r["dense_rank"]}
                text = plan.query.as_string(tx)
                explain = await (await tx.execute("EXPLAIN " + text, plan.params)).fetchall()
                lines = "\n".join(r["QUERY PLAN"] for r in explain)
                index = (
                    corpus.spaces
                    and (
                        await corpus.rows(
                            f"SELECT index_name FROM {t('embedding_spaces')} WHERE compatibility_key = %s", key
                        )
                    )[0]["index_name"]
                )
                if form == "ann":
                    assert index in lines, lines
                else:
                    assert index not in lines, lines
        assert len(found["exact"]) == 50
        overlaps.append(len(found["ann"] & found["exact"]) / 50)
    assert min(overlaps) >= 0.9, overlaps


# ------------------------------------------------------------------------------------------- T19: the query log


async def test_every_search_writes_one_query_log_row(corpus, client, signer):
    ds, doc = await leave_corpus(corpus)
    res = await client.post(
        "/api/v1/search", json={"query": "annual  leave", "datasetIds": [ds]}, headers=admin_token(signer, corpus)
    )
    query_id = res.json()["queryId"]
    await querylog.flush()
    [row] = await corpus.rows(f"SELECT * FROM {corpus.t('retrieval_query_logs')} WHERE query_id = %s", query_id)
    assert row["origin"] == "search" and row["query_text"] == "annual leave" and row["mode"] == "hybrid"
    assert [str(d) for d in row["dataset_ids"]] == [ds] and row["top_k"] == 8 and row["error_code"] is None
    assert row["result_count"] == len(res.json()["results"]) and str(row["result_chunk_ids"][0]) == doc.chunk_ids[0]
    assert row["actor_sub"] and row["total_ms"] >= 0 and row["diagnostics"]["groups"][0]["form"] == "exact"
    empty = await search(corpus, [uuid7()], "annual leave")
    await querylog.flush()
    [row] = await corpus.rows(f"SELECT * FROM {corpus.t('retrieval_query_logs')} WHERE query_id = %s", empty.query_id)
    assert row["no_context_reason"] == "no_ready_documents" and row["origin"] == "chat"


async def test_a_failed_search_is_logged_with_its_code(corpus):
    await corpus.space("retired/model@1536")
    lost = await corpus.dataset("retired/model@1536")
    await corpus.document(lost, ["Annual leave."], key="retired/model@1536")
    with pytest.raises(Problem):
        await search(corpus, [lost], "annual leave")
    await querylog.flush()
    rows = await corpus.rows(f"SELECT * FROM {corpus.t('retrieval_query_logs')}")
    assert [r["error_code"] for r in rows] == ["EUR-RET-0503"] and rows[0]["degraded"]


async def test_a_query_log_that_cannot_be_written_never_fails_the_search(corpus, caplog):
    ds, _ = await leave_corpus(corpus)
    await corpus.admin.execute(f"ALTER TABLE {corpus.t('retrieval_query_logs')} RENAME TO rql_hidden")
    try:
        r = await search(corpus, [ds], "annual leave")
        assert r.contexts
        await querylog.flush()
        assert any("query log row could not be written" in m for m in caplog.messages)
    finally:
        await corpus.admin.execute(f'ALTER TABLE "t_{corpus.org_key}".rql_hidden RENAME TO retrieval_query_logs')


async def test_the_retention_sweep_deletes_only_old_rows(corpus):
    ds, _ = await leave_corpus(corpus)
    keep = await search(corpus, [ds], "annual leave")
    old = await search(corpus, [ds], "sick leave")
    await querylog.flush()
    await corpus.admin.execute(
        f"UPDATE {corpus.t('retrieval_query_logs')} SET ts = now() - interval '31 days' WHERE query_id = %s",
        (old.query_id,),
    )
    out = await querylog.sweep(corpus.chassis, 30)
    assert out["deletedQueryLogs"] >= 1
    ids = {str(r["query_id"]) for r in await corpus.rows(f"SELECT query_id FROM {corpus.t('retrieval_query_logs')}")}
    assert ids == {keep.query_id}


def test_the_sweep_is_a_daily_worker_job():
    [job] = retrieval.periodic_jobs
    assert job.name == "retrieval.querylog_retention" and job.every_s == 86400 and job.lock_key == 7340201


# ------------------------------------------------------------------------------------- T20: the second defence


async def test_a_row_outside_the_scope_fails_the_search(corpus, monkeypatch):
    ds, _ = await leave_corpus(corpus)
    other = await corpus.dataset()
    stray = await corpus.document(other, ["Annual leave elsewhere."], title="Stray")
    real = statement.run

    async def leaky(tx, plan):
        rows = await real(tx, plan)
        return [*rows, {**rows[-1], "chunk_id": stray.chunk_ids[0], "dataset_id": other}]

    monkeypatch.setattr(statement, "run", leaky)
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave")
    assert err.value.status == 500 and err.value.code == "EUR-API-0500"


# ---------------------------------------------------------------------------------------- N1: neighbours


async def test_neighbours_are_the_chunks_around_in_the_same_version_and_section(corpus):
    ds = await corpus.dataset()
    doc = await corpus.document(
        ds,
        ["Part zero.", "Part one.", "Part two.", "Part three."],
        sections=["s1", "s1", "s1", "s2"],
        overlaps=[0, 4, 4, 0],
        pages=[(1, 1), (1, 2), (2, 2), (3, 3)],
    )
    r = await search(corpus, [ds], "part two", top_k=8, min_relevance=0.0)
    two = next(c for c in r.contexts if c.text == "Part two.")
    assert (two.seq, two.section_id, two.overlap_chars, two.page_offsets) == (2, "s1", 4, (0,))
    refs = [
        retrieval.NeighbourRef(c.chunk_id, c.dataset_id, c.document_id, c.index_version, c.section_id, c.seq)
        for c in r.contexts
    ]
    around = await retrieval.neighbours(corpus.ctx, refs, dataset_ids=[ds])
    by_seq = {c.seq: around[c.chunk_id] for c in r.contexts}
    assert by_seq[2].previous.text == "Part one." and by_seq[2].next is None, "seq 3 is another section"
    assert by_seq[0].previous is None and by_seq[0].next.seq == 1
    assert by_seq[1].previous.seq == 0 and by_seq[1].next.overlap_chars == 4
    # Not inside the allowed datasets, or a version that is no longer active: no neighbours.
    nothing = await retrieval.neighbours(corpus.ctx, refs, dataset_ids=[uuid7()])
    assert all(n.previous is None and n.next is None for n in nothing.values())
    await corpus.add_version(doc, ["New zero.", "New one."], 2)
    await corpus.set_state(doc, status="indexed", active=2)
    stale = await retrieval.neighbours(corpus.ctx, refs, dataset_ids=[ds])
    assert all(n.previous is None and n.next is None for n in stale.values())


# ----------------------------------------------------------------------------- after the independent review


async def test_a_deadline_bound_embedding_always_ends_in_504(corpus, monkeypatch):
    """The deadline, not the embedding's own 1,500 ms cap, limits the wait: always 504, never a 503 by a rounding."""
    ds, _ = await leave_corpus(corpus)

    async def slow(req):
        await asyncio.sleep(5)

    monkeypatch.setattr(gateway, "embed", slow)
    for _ in range(10):
        with pytest.raises(Problem) as err:
            await search(corpus, [ds], "annual leave", deadline=retrieval.Deadline.after_ms(60))
        assert err.value.code == "EUR-RET-5041"


async def test_two_working_spaces_are_searched_each_with_its_own_vector_and_floor(corpus, monkeypatch):
    """After a model change a request can span two spaces. Each is embedded in its own space and judged by its own
    floor; the statement statistics stay with their space."""
    from eurus_ai.modules.gateway.adapters.local import embed_text

    ds, doc = await leave_corpus(corpus)
    await corpus.space("second/model@1536", floors=(0.03, 0.99))
    second = await corpus.dataset("second/model@1536")
    other = await corpus.document(second, ["Annual leave rules in the second space."], key="second/model@1536")
    real = gateway.embed
    asked = []

    async def two_spaces(req):
        asked.append(req.vector_space_id)
        if req.vector_space_id == "second/model@1536":
            vecs = tuple(tuple(embed_text(t, 1536)) for t in req.inputs)
            return gateway.EmbedResult("second/model@1536", 1536, vecs, gateway.Usage(), "fake", ())
        return await real(req)

    monkeypatch.setattr(gateway, "embed", two_spaces)
    r = await search(corpus, [ds, second], "annual leave rules")
    assert sorted(asked) == ["local/hash-bow@1536", "second/model@1536"]
    assert r.contexts and {c.dataset_id for c in r.contexts} == {ds}, "the second space's 0.99 floor drops its chunk"
    groups = {g["embeddingSpaceId"]: g for g in r.diagnostics["groups"]}
    assert groups[corpus.spaces["second/model@1536"]["id"]]["minRelevance"] == pytest.approx(0.99)
    assert groups[corpus.spaces["second/model@1536"]["id"]]["dense"]["n"] == 1
    assert 1 <= groups[corpus.spaces["local/hash-bow@1536"]["id"]]["dense"]["n"] <= len(doc.chunk_ids)
    both = await search(corpus, [ds, second], "annual leave rules", min_relevance=0.0)
    assert other.chunk_ids[0] in {c.chunk_id for c in both.contexts}


async def test_a_pool_that_stays_busy_until_the_deadline_ends_in_504_and_is_logged(corpus, monkeypatch):
    from contextlib import asynccontextmanager

    from psycopg_pool import PoolTimeout

    ds, _ = await leave_corpus(corpus)
    db = corpus.chassis.db
    real = db.tenant_tx
    blocked = {"on": True}

    @asynccontextmanager
    async def busy(ctx, *, timeout_s=None):
        if blocked["on"] and ctx.user_id == "tester":
            await asyncio.sleep(timeout_s or 0)
            raise PoolTimeout("busy")
        async with real(ctx, timeout_s=timeout_s) as tx:
            yield tx

    monkeypatch.setattr(db, "tenant_tx", busy)
    t0 = time.monotonic()
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave", deadline=retrieval.Deadline.after_ms(200))
    assert err.value.code == "EUR-RET-5041" and time.monotonic() - t0 < 0.4
    blocked["on"] = False
    await querylog.flush()
    rows = await corpus.rows(f"SELECT error_code FROM {corpus.t('retrieval_query_logs')}")
    assert [r["error_code"] for r in rows] == ["EUR-RET-5041"]


async def test_a_database_error_that_is_not_a_problem_is_raised_and_still_logged(corpus, monkeypatch):
    ds, _ = await leave_corpus(corpus)

    async def locked(tx, plan):
        raise psycopg.errors.LockNotAvailable("lock timeout")

    monkeypatch.setattr(statement, "run", locked)
    with pytest.raises(psycopg.errors.LockNotAvailable):
        await search(corpus, [ds], "annual leave")
    await querylog.flush()
    rows = await corpus.rows(f"SELECT error_code FROM {corpus.t('retrieval_query_logs')}")
    assert [r["error_code"] for r in rows] == ["EUR-API-0503"]


async def test_a_hanging_query_log_write_never_delays_the_answer(corpus, admin):
    ds, _ = await leave_corpus(corpus)
    await search(corpus, [ds], "annual leave")  # warm the connections
    await querylog.flush()
    t0 = time.monotonic()
    plain = await search(corpus, [ds], "annual leave")
    normal = time.monotonic() - t0
    await querylog.flush()
    async with admin.transaction():
        await admin.execute(f"LOCK TABLE {corpus.t('retrieval_query_logs')} IN ACCESS EXCLUSIVE MODE")
        t0 = time.monotonic()
        r = await search(corpus, [ds], "annual leave")
        blocked = time.monotonic() - t0
        assert r.contexts and [c.chunk_id for c in r.contexts] == [c.chunk_id for c in plain.contexts]
        assert blocked < normal + 0.1, "the answer did not wait for the log row"
        await querylog.flush()  # the write gave up after its own limit, while the lock was held
    ids = {str(x["query_id"]) for x in await corpus.rows(f"SELECT query_id FROM {corpus.t('retrieval_query_logs')}")}
    assert r.query_id not in ids and plain.query_id in ids


async def test_the_hnsw_form_through_retrieve_and_its_exact_fallback(corpus, monkeypatch):
    ds = await corpus.dataset()
    await corpus.document(ds, [f"Annual leave rule {i} for staff." for i in range(60)], title="Big")
    small = await corpus.dataset()
    target = await corpus.document(small, [f"Leave note {i} about holidays." for i in range(60)], title="Small")
    await corpus.build_index()
    settings(exact_max_chunks=0)
    r = await search(corpus, [ds], "annual leave rule staff", min_relevance=0.0)
    [g] = r.diagnostics["groups"]
    assert g["form"] == "ann" and "annFallback" not in g and g["dense"]["n"] == 50
    # A document filter always takes the exact form.
    r = await search(corpus, [small], "leave note", min_relevance=0.0, document_ids=(target.document_id,))
    assert r.diagnostics["groups"][0]["form"] == "exact"
    # An index search that stops early (a dataset that is a small part of a big space) finds too few chunks: the same
    # search runs again in the exact form and finds them all. The early stop is simulated (dropping most of the index
    # form's rows): a table this small is scanned without the index anyway.
    real = statement.run

    async def stopped_early(tx, plan):
        rows = await real(tx, plan)
        if plan.form == "ann":
            kept = [x for x in rows if x["dense_rank"] is not None][:7]
            return [{**x, "n_visible": 7} for x in kept] or [{**rows[0], "n_visible": 7}]
        return rows

    monkeypatch.setattr(statement, "run", stopped_early)
    r = await search(corpus, [small], "leave note holidays", top_k=32, min_relevance=0.0)
    [g] = r.diagnostics["groups"]
    assert g["form"] == "exact" and g["annFallback"] < 50 and g["dense"]["n"] == 50
    assert {c.dataset_id for c in r.contexts} == {small}


async def test_semantic_strategy_uses_only_the_vector_channel(client, signer, corpus):
    ds, _ = await leave_corpus(corpus)
    res = await client.post(
        "/api/v1/search",
        json={"query": "annual leave", "datasetIds": [ds], "strategy": "semantic", "include": {"diagnostics": True}},
        headers=admin_token(signer, corpus),
    )
    body = res.json()
    assert res.status_code == 200 and body["strategy"] == "semantic" and body["results"]
    assert all(x["channels"] == ["vector"] for x in body["results"])
    assert body["diagnostics"]["groups"][0]["lexical"] == {"n": 0, "strict": 0, "relaxed": 0}


async def test_the_route_follows_the_top_k_setting_when_the_request_has_none(client, signer, corpus):
    ds, _ = await leave_corpus(corpus)
    settings(top_k=2)
    res = await client.post(
        "/api/v1/search",
        json={"query": "leave days", "datasetIds": [ds], "minRelevance": 0},
        headers=admin_token(signer, corpus),
    )
    assert res.json()["page"]["limit"] == 2 and len(res.json()["results"]) == 2


async def test_an_empty_document_filter_is_refused_in_process_too(corpus):
    ds, _ = await leave_corpus(corpus)
    with pytest.raises(Problem) as err:
        await search(corpus, [ds], "annual leave", document_ids=())
    assert err.value.code == "EUR-RET-4223"


async def test_a_question_of_only_excluded_words_does_not_flood_the_keyword_channel(corpus):
    ds, _ = await leave_corpus(corpus)
    r = await search(corpus, [ds], "-leave -days", min_relevance=0.0)
    lex = r.diagnostics["groups"][0]["lexical"]
    assert lex == {"n": 0, "strict": 0, "relaxed": 0}


async def test_neighbours_with_no_section_and_with_refs_outside_the_allowed_datasets(corpus):
    ds = await corpus.dataset()
    doc = await corpus.document(ds, ["One.", "Two.", "Three."])  # a text document: no section ids
    other = await corpus.dataset()
    stray = await corpus.document(other, ["Elsewhere one.", "Elsewhere two."])

    def ref(d, i):
        return retrieval.NeighbourRef(d.chunk_ids[i], d.dataset_id, d.document_id, 1, None, i)

    around = await retrieval.neighbours(corpus.ctx, [ref(doc, 1), ref(stray, 0)], dataset_ids=[ds])
    assert around[doc.chunk_ids[1]].previous.text == "One." and around[doc.chunk_ids[1]].next.text == "Three."
    assert around[stray.chunk_ids[0]].previous is None and around[stray.chunk_ids[0]].next is None
    with pytest.raises(Problem):
        await retrieval.neighbours(corpus.ctx, [ref(doc, 1)] * 65, dataset_ids=[ds])
    with pytest.raises(Problem):
        await retrieval.neighbours(corpus.ctx, [ref(doc, 1)], dataset_ids=[])
