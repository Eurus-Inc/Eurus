from eurus_ai.modules.ingestion.chunk import chunk_document, count_tokens
from eurus_ai.modules.ingestion.parse import Page

MD = """# Leave policy

## Annual leave

Employees get 25 days of annual leave. Leave accrues monthly.

## Sick leave

Employees get 10 days of sick leave per year.
"""


def test_sections_become_separate_chunks_with_a_contextual_heading():
    chunks = chunk_document("HR handbook", [Page(None, MD)])
    assert [c.section_path for c in chunks] == [("Leave policy", "Annual leave"), ("Leave policy", "Sick leave")]
    assert chunks[0].heading == "HR handbook > Leave policy > Annual leave"
    assert "25 days" in chunks[0].content and "sick" not in chunks[0].content.lower()
    assert [c.seq for c in chunks] == [0, 1]


def test_long_text_is_split_near_the_size_limit_with_overlap():
    sentence = "The quick brown fox jumps over the lazy dog near the river bank."
    text = "\n\n".join(" ".join([sentence] * 8) for _ in range(30))
    chunks = chunk_document("Doc", [Page(None, text)], size=200, overlap=30, min_tokens=20)
    assert len(chunks) > 3
    assert all(c.tokens <= 200 + 30 + 5 for c in chunks)  # size plus the overlap prefix
    assert chunks[1].content.startswith("The quick brown fox")  # overlap carried over


def test_a_single_huge_paragraph_is_split_at_sentences():
    text = " ".join(f"Sentence number {i} says something useful." for i in range(400))
    chunks = chunk_document("Doc", [Page(None, text)], size=120, overlap=0, min_tokens=10)
    assert len(chunks) > 5
    assert all(c.tokens <= 125 for c in chunks)
    assert "".join(c.content for c in chunks).count("Sentence number") == 400


def test_chunks_never_cross_pages_and_record_them():
    pages = [Page(1, "First page text about apples."), Page(2, "Second page text about oranges.")]
    chunks = chunk_document("Doc", pages)
    assert [(c.page_from, c.page_to) for c in chunks] == [(1, 1), (2, 2)]
    assert "oranges" not in chunks[0].content


def test_a_short_tail_is_merged_into_the_previous_chunk():
    long = " ".join(["word"] * 150)
    chunks = chunk_document("Doc", [Page(None, f"{long}\n\nshort tail here")], size=120, overlap=0, min_tokens=50)
    assert chunks[-1].content.endswith("short tail here")
    assert all(c.tokens >= 50 for c in chunks)


def test_empty_text_gives_no_chunks_and_chunking_is_deterministic():
    assert chunk_document("Doc", [Page(None, "  \n\n  ")]) == []
    assert chunk_document("Doc", [Page(None, MD)]) == chunk_document("Doc", [Page(None, MD)])
    assert count_tokens("one two three four") == 6


def test_text_without_spaces_is_still_split_into_bounded_chunks():
    from eurus_ai.modules.ingestion.chunk import MAX_CHUNK_CHARS

    for blob in ("あ" * 50_000, "A" * 50_000, '{"a":1},' * 8_000):
        chunks = chunk_document("Doc", [Page(None, blob)])
        assert len(chunks) > 5
        assert all(len(c.content) <= MAX_CHUNK_CHARS * 1.2 for c in chunks), blob[:5]
