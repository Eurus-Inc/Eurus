"""The pure parts of retrieval, with plain values (step 8 design, tests T15 and T17).

Fusion arithmetic and ties, the pool / floor / soft cap / order rules, the relaxed query builder, snippets, the
deadline, the settings, what the search statement writes into its SQL text, and the calibration of the `local`
embedder's floors on the fixed evaluation corpus. No database and no gateway.
"""

import math
import time

import pytest

from eurus_ai.chassis.settings import SettingsError
from eurus_ai.modules.gateway.adapters.local import embed_text
from eurus_ai.modules.gateway.adapters.local import words as local_words
from eurus_ai.modules.ingestion.settings import load_ingestion_settings
from eurus_ai.modules.retrieval import fuse, score, snippet, statement
from eurus_ai.modules.retrieval.deadline import Deadline
from eurus_ai.modules.retrieval.lexical import normalise_query, query_words, relaxed_query
from eurus_ai.modules.retrieval.query_embed import unit_vector
from eurus_ai.modules.retrieval.scope import Group
from eurus_ai.modules.retrieval.settings import load_retrieval_settings
from eurus_ai.modules.retrieval.types import NoContextReason

from .retrieval_eval import QUESTIONS, SECTIONS

# ------------------------------------------------------------------------------------------------------- fusion


def test_rrf_adds_one_over_k_plus_rank_for_every_channel_that_found_a_chunk():
    out = fuse.rrf([fuse.Channel("vector", 1.0, ["a", "c", "e", "b"]), fuse.Channel("lexical", 1.0, ["b", "d", "a"])])
    values = {f.chunk_id: f.rrf for f in out}
    assert values["a"] == pytest.approx(1 / 61 + 1 / 63)
    assert values["b"] == pytest.approx(1 / 64 + 1 / 61)
    assert values["c"] == pytest.approx(1 / 62) and values["d"] == pytest.approx(1 / 62)
    assert [f.chunk_id for f in out] == ["a", "b", "c", "d", "e"], "ties (c and d) are ordered by chunk id"
    assert out[0].ranks == {"vector": 1, "lexical": 3} and out[2].ranks == {"vector": 2}


def test_rrf_ties_are_ordered_by_chunk_id_not_by_which_channel_came_first():
    out = fuse.rrf([fuse.Channel("vector", 1.0, ["z"]), fuse.Channel("lexical", 1.0, ["a"])])
    assert [f.chunk_id for f in out] == ["a", "z"]


def test_rrf_weights_k_empty_lists_and_bad_input():
    out = fuse.rrf([fuse.Channel("vector", 2.0, ["a"]), fuse.Channel("lexical", 0.5, ["b"])], k=10)
    assert [(f.chunk_id, round(f.rrf, 6)) for f in out] == [("a", round(2 / 11, 6)), ("b", round(0.5 / 11, 6))]
    assert fuse.rrf([]) == [] and fuse.rrf([fuse.Channel("vector", 1.0, [])]) == []
    only = fuse.rrf([fuse.Channel("vector", 1.0, ["x", "y"])])
    assert [f.chunk_id for f in only] == ["x", "y"]
    with pytest.raises(ValueError):
        fuse.rrf([fuse.Channel("vector", -1.0, ["a"])])
    with pytest.raises(ValueError):
        fuse.rrf([fuse.Channel("vector", 1.0, ["a", "a"])])
    with pytest.raises(ValueError):
        fuse.rrf([fuse.Channel("vector", 1.0, ["a"])], k=0)


# ---------------------------------------------------------------------------------------------------- scoring


def cand(cid: str, doc: str, sim: float | None, rrf: float, floor: float = 0.4) -> score.Candidate:
    return score.Candidate(cid, doc, sim, rrf, floor)


def test_the_design_worked_example():
    """Step 8 design, section 12.5: topK 3, floor 0.40 (the cap of 4 is not reached here)."""
    cs = [
        cand("a", "d1", 0.71, 1 / 61 + 1 / 63),
        cand("b", "d1", 0.55, 1 / 64 + 1 / 61),
        cand("c", "d2", 0.62, 1 / 62),
        cand("d", "d3", 0.31, 1 / 62),
        cand("e", "d2", 0.48, 1 / 63),
    ]
    out = score.choose(cs, top_k=3)
    assert [s.candidate.chunk_id for s in out.chosen] == ["a", "c", "b"]
    assert out.reason is None and out.pool == 5 and out.below_threshold == 1


def test_the_pool_is_cut_by_rrf_before_scoring():
    # A chunk with a high cosine but a poor RRF rank never reaches scoring when the pool is full.
    cs = [cand(f"c{i}", f"d{i}", 0.5, 1 / (60 + i)) for i in range(1, 5)] + [cand("late", "dx", 0.99, 1 / 200)]
    out = score.choose(cs, top_k=2, pool_factor=2)
    assert out.pool == 4 and "late" not in {s.candidate.chunk_id for s in out.chosen}


def test_scores_are_clamped_and_nan_never_passes():
    assert score.clamp_score(1.2) == 1.0 and score.clamp_score(-0.3) == 0.0 and score.clamp_score(math.nan) == 0.0
    out = score.choose([cand("a", "d", math.nan, 0.1, floor=0.01), cand("b", "d", -0.5, 0.05, floor=0.0)], top_k=5)
    assert [(s.candidate.chunk_id, s.score) for s in out.chosen] == [("b", 0.0)]


def test_empty_reasons():
    assert score.choose([], top_k=3).reason is NoContextReason.NO_CANDIDATES
    below = score.choose([cand("a", "d", 0.3, 0.1)], top_k=3)
    assert below.reason is NoContextReason.BELOW_THRESHOLD and below.below_threshold == 1
    missing = score.choose([cand("a", "d", None, 0.1)], top_k=3)
    assert missing.reason is NoContextReason.NO_CANDIDATES and missing.missing_vector == 1
    exact = score.choose([cand("a", "d", 1.0, 0.1, floor=1.0)], top_k=3)
    assert [s.candidate.chunk_id for s in exact.chosen] == ["a"], "the floor is inclusive"


def test_each_candidate_is_judged_against_its_own_floor():
    out = score.choose([cand("a", "d1", 0.10, 0.2, floor=0.08), cand("b", "d2", 0.30, 0.1, floor=0.40)], top_k=5)
    assert [s.candidate.chunk_id for s in out.chosen] == ["a"]


@pytest.mark.parametrize(
    ("docs", "top_k", "expected_per_doc"),
    [
        (["x"] * 10, 8, {"x": 8}),  # one document: the cap would leave slots empty, so they are refilled
        (["x"] * 10 + ["y"] * 10, 8, {"x": 4, "y": 4}),  # 4 each fill the 8 slots
        # x stops at 4; the other documents fill the rest in score order, so the last one (u) gets no slot.
        (["x"] * 10 + ["y", "z", "w", "v", "u"], 8, {"x": 4, "y": 1, "z": 1, "w": 1, "v": 1}),
    ],
)
def test_the_soft_cap_limits_one_document_and_refills_free_slots(docs, top_k, expected_per_doc):
    cs = [cand(f"c{i:02}", d, 0.9 - i * 0.01, 1 / (60 + i)) for i, d in enumerate(docs)]
    out = score.choose(cs, top_k=top_k, pool_factor=4, max_per_document=4)
    counts: dict[str, int] = {}
    for s in out.chosen:
        counts[s.candidate.document_id] = counts.get(s.candidate.document_id, 0) + 1
    assert counts == expected_per_doc and len(out.chosen) == top_k
    assert [s.score for s in out.chosen] == sorted((s.score for s in out.chosen), reverse=True)


def test_order_is_score_then_rrf_then_chunk_id():
    out = score.choose([cand("b", "d1", 0.5, 0.01), cand("a", "d2", 0.5, 0.01), cand("c", "d3", 0.5, 0.02)], top_k=3)
    assert [s.candidate.chunk_id for s in out.chosen] == ["c", "a", "b"]


def test_choose_refuses_bad_limits():
    for kw in ({"top_k": 0}, {"top_k": 1, "pool_factor": 0}, {"top_k": 1, "max_per_document": 0}):
        with pytest.raises(ValueError):
            score.choose([cand("a", "d", 0.5, 0.1)], **kw)


# --------------------------------------------------------------------------------------------- query text


def test_the_query_is_normalised_and_checked():
    assert normalise_query("  how   many\n\tdays ") == "how many days"
    assert normalise_query("Cafe\u0301") == "Café", "NFC"
    for bad in ("", "   ", "a\x00b", "x" * 4001):
        assert normalise_query(bad) is None
    assert normalise_query("x" * 4000) == "x" * 4000


def test_the_relaxed_query_has_only_words_and_bars():
    assert relaxed_query("How many leave days do NEW employees get?") == "many | leave | days | new | employees | get"
    assert relaxed_query("what is this") is None, "only stop words: no relaxed pass"
    hostile = "'); DROP TABLE chunks; -- & | ! <-> :* \\ \" leave"
    q = relaxed_query(hostile)
    assert q == "drop | table | chunks | leave"
    assert all(part.isalnum() for part in q.split(" | "))
    assert len(relaxed_query(" ".join(f"w{i}" for i in range(100))).split(" | ")) == 32
    assert relaxed_query("leave Leave LEAVE") == "leave"
    assert query_words("HR-POL-12 policy") == ["hr", "pol", "12", "policy"]


# ------------------------------------------------------------------------------------------------- snippets


def test_snippets_are_short_plain_and_centred_on_a_question_word():
    text = ("Intro words. " * 40) + "New employees receive twenty days of annual leave. " + ("Closing words. " * 40)
    s = snippet.snippet(text, ["annual", "leave"])
    assert len(s) <= 300 and "annual leave" in s and s.startswith("…") and s.endswith("…")
    assert snippet.snippet("short   text\n here", ["x"]) == "short text here"
    head = snippet.snippet("word " * 200, ["absent"])
    assert len(head) <= 300 and not head.startswith("…") and head.endswith("…")
    assert snippet.snippet("<b>bold</b> " * 50, []).count("<b>") > 0, "plain text: escaping is the viewer's job"
    # A word inside another word does not count as a hit.
    s2 = snippet.snippet(("leaves " * 80) + "leave here " + ("x " * 100), ["leave"])
    assert "leave here" in s2


# ------------------------------------------------------------------------------------------------- deadline


def test_the_deadline_keeps_the_earlier_and_caps_each_step():
    d = Deadline.after_ms(1000)
    assert d.earliest(Deadline.after_ms(100)).left_ms() <= 100
    assert d.earliest(Deadline.after_ms(5000)) is d and d.earliest(None) is d
    assert d.cap_ms(200) == 200 and Deadline.after_ms(50).cap_ms(200) <= 50
    gone = Deadline(time.monotonic() - 1)
    assert gone.expired() and gone.left_ms() == 0 and gone.cap_ms(200) == 1


# --------------------------------------------------------------------------------------------------- settings


def test_settings_have_the_mbd_defaults_and_are_checked():
    s = load_retrieval_settings({})
    assert (s.timeout_ms, s.embed_timeout_ms, s.statement_timeout_ms) == (4000, 1500, 2000)
    assert (s.candidates_per_channel, s.rrf_k, s.top_k, s.pool_factor) == (50, 60, 8, 2)
    assert (s.min_relevance, s.max_per_document, s.lexical_relax_below) == (0.4, 4, 10)
    assert (s.exact_max_chunks, s.hnsw_ef_search, s.hnsw_iterative_scan, s.hnsw_max_scan_tuples) == (
        20_000,
        100,
        "relaxed_order",
        20_000,
    )
    assert s.query_log_retention_days == 30
    assert load_retrieval_settings({"EURUS_RETRIEVAL_MAX_PER_DOCUMENT": "5"}).max_per_document == 5
    with pytest.raises(SettingsError) as err:
        load_retrieval_settings(
            {
                "EURUS_RETRIEVAL_TOP_K": "33",
                "EURUS_RETRIEVAL_MIN_RELEVANCE": "1.5",
                "EURUS_RETRIEVAL_HNSW_ITERATIVE_SCAN": "fast",
                "EURUS_RETRIEVAL_TIMEOUT_MS": "-1",
            }
        )
    text = str(err.value)
    for name in ("TOP_K", "MIN_RELEVANCE", "ITERATIVE_SCAN", "TIMEOUT_MS"):
        assert name in text


# ------------------------------------------------------------------------------------------- the statement


def group(**kw) -> Group:
    base = dict(
        embedding_space_id="0193a0f0-0000-7000-8000-000000000001",
        compatibility_key="local/hash-bow@1536",
        model_class="embed.default",
        dims=1536,
        min_similarity=0.03,
        min_relevance=0.08,
        ann_ready=True,
        dataset_ids=("0193a0f0-0000-7000-8000-00000000d001",),
        visible_chunks=50_000,
    )
    base.update(kw)
    return Group(**base)


def test_the_form_is_exact_unless_the_index_is_needed_and_usable():
    assert statement.choose_form(group(), exact_max_chunks=20_000, has_document_filter=False) == "ann"
    assert statement.choose_form(group(visible_chunks=20_000), exact_max_chunks=20_000, has_document_filter=False) == (
        "exact"
    )
    assert statement.choose_form(group(ann_ready=False), exact_max_chunks=20_000, has_document_filter=False) == "exact"
    assert statement.choose_form(group(), exact_max_chunks=20_000, has_document_filter=True) == "exact"


def build(form: str, **kw):
    return statement.build(
        group(**kw),
        vector_text="[1,0]",
        question="leave'); DROP TABLE x; --",
        relaxed="leave",
        document_ids=None,
        mode="hybrid",
        k=50,
        relax_below=10,
        form=form,
    )


def test_only_our_own_space_id_and_size_are_written_into_the_sql_text():
    ann = build("ann").query.as_string(None)
    assert "'0193a0f0-0000-7000-8000-000000000001'::uuid" in ann and "halfvec(1536)" in ann
    assert "DROP TABLE" not in ann, "the question is always a parameter"
    exact = build("exact").query.as_string(None)
    assert "halfvec(1536)" not in exact and "+ 0" in exact
    with pytest.raises(ValueError):
        build("ann", embedding_space_id="1'; DROP TABLE x; --")
    with pytest.raises(ValueError):
        build("ann", dims=5000)
    semantic = statement.build(
        group(),
        vector_text="[1]",
        question="q",
        relaxed=None,
        document_ids=None,
        mode="semantic",
        k=50,
        relax_below=10,
        form="exact",
    ).query.as_string(None)
    assert "websearch_to_tsquery" not in semantic


def test_unit_vectors_refuse_unusable_input():
    assert unit_vector([3.0, 4.0], 2) == pytest.approx([0.6, 0.8])
    for bad in ([1.0], [0.0, 0.0], [math.nan, 1.0], [math.inf, 1.0]):
        assert unit_vector(bad, 2) is None


# --------------------------------------------------------------------------------- T15: the local floors


def test_the_local_floors_separate_related_from_unrelated_texts():
    """The `local` embedder hashes words, so its cosines are much lower than a real model's. Its floors are not copied
    from real models (0.20 / 0.40): they are the values this test confirms on the fixed handbook corpus. Every question
    must score its own section at or above the precision floor, and almost every section sharing no word with the
    question (hash collisions make a few unavoidable) must score below it."""
    low, high = load_ingestion_settings({}).local_floors
    assert (low, high) == (0.03, 0.08)

    def cos(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    vectors = {t: embed_text(f"Staff handbook > Staff handbook > {t}\n\n{x}", 1536) for t, x in SECTIONS.items()}
    related, unrelated = [], []
    for question, title in QUESTIONS:
        qv = embed_text(question, 1536)
        qw = set(local_words(question))
        for t, v in vectors.items():
            c = cos(qv, v)
            if t == title:
                related.append(c)
            elif not qw & set(local_words(f"Staff handbook {t} {SECTIONS[t]}")):
                unrelated.append(c)
    assert min(related) >= high > low, f"a related section scored {min(related):.3f}"
    assert sum(u >= high for u in unrelated) / len(unrelated) <= 0.05
    assert len(unrelated) > 200


def test_a_long_question_never_makes_snippets_slow():
    """A 4,000-character question of distinct words over 32 long chunks: one pattern of at most 32 words, not one
    regex per word (the event loop must not stall)."""
    from eurus_ai.modules.retrieval.lexical import query_words as words_of

    question = " ".join(f"q{i}" for i in range(1300))[:4000]
    words = words_of(question)
    assert len(words) == 32
    chunk = ("some ordinary words of a chunk " * 90)[:2500]
    t0 = time.monotonic()
    for _ in range(32):
        snippet.snippet(chunk, words)
    assert time.monotonic() - t0 < 0.1


def test_excluded_words_are_not_looked_for():
    assert query_words("leave -days -sick holiday") == ["leave", "holiday"]
    assert relaxed_query("-leave -days") is None
    from eurus_ai.modules.retrieval.lexical import strict_query

    assert strict_query("-leave -days") is None and strict_query('"annual leave" -sick') == '"annual leave" -sick'


def test_the_new_time_settings_are_checked():
    s = load_retrieval_settings({})
    assert (s.scope_timeout_ms, s.query_log_write_timeout_ms, s.query_log_sweep_interval_s) == (500, 200, 86_400)
    with pytest.raises(SettingsError):
        load_retrieval_settings({"EURUS_RETRIEVAL_SCOPE_TIMEOUT_MS": "1"})
    with pytest.raises(SettingsError):
        load_retrieval_settings({"EURUS_RETRIEVAL_QUERY_LOG_SWEEP_INTERVAL_S": "1"})


async def test_an_embedding_cut_by_the_deadline_is_out_of_time_even_a_moment_early(monkeypatch):
    """The timer may fire a moment before the deadline (whole milliseconds). The limit that applied is decided before
    waiting, so the answer is still "out of time" (504), never "the provider is slow" (503)."""
    import asyncio

    from eurus_ai.chassis.tenant import TenantContext
    from eurus_ai.modules import gateway
    from eurus_ai.modules.retrieval import query_embed

    async def slow(req):
        await asyncio.sleep(5)

    monkeypatch.setattr(gateway, "embed", slow)
    monkeypatch.setattr(Deadline, "expired", lambda self: False)  # as if the timer fired just before the deadline
    ctx = TenantContext(org_key="tunit", org_id="o", user_id="u")
    with pytest.raises(query_embed.DeadlineReached):
        await query_embed.embed_question(
            ctx, group(), "annual leave", deadline=Deadline.after_ms(30), cap_ms=1500, request_id=None, turn_id=None
        )
    with pytest.raises(query_embed.Unavailable):
        await query_embed.embed_question(
            ctx, group(), "annual leave", deadline=Deadline.after_ms(2000), cap_ms=30, request_id=None, turn_id=None
        )
