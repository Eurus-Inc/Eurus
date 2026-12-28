"""The question as text: normalising it, and the relaxed "any word" query (step 8 design, sections 10.1 and 11.4).

The STRICT keyword query is PostgreSQL's own `websearch_to_tsquery(question)`: "all of these words", with quotes, `or`
and `-word`, and it never fails on odd input. When it finds fewer than 10 chunks, a RELAXED query accepts any of the
question's words. That query is built here, and only from runs of letters and digits, so it can contain nothing but
words and ` | `: `to_tsquery` cannot fail on it and the question can never change the query's meaning (rule R8).
"""

import re
import unicodedata

MAX_QUERY_CHARS = 4000
MAX_RELAXED_WORDS = 32

_WORD = re.compile(r"[^\W_]+")
_SPACE = re.compile(r"\s+")

# PostgreSQL's `english` stop-word list (the Snowball list it ships), as data: words this common would make the relaxed
# "any word" query match almost every chunk. The strict query drops them by itself for English chunks.
ENGLISH_STOP_WORDS = frozenset(
    """i me my myself we our ours ourselves you your yours yourself yourselves he him his himself she her hers herself
    it its itself they them their theirs themselves what which who whom this that these those am is are was were be been
    being have has had having do does did doing a an the and but if or because as until while of at by for with about
    against between into through during before after above below to from up down in out on off over under again further
    then once here there when where why how all any both each few more most other some such no nor not only own same so
    than too very s t can will just don should now""".split()
)


def normalise_query(text: str) -> str | None:
    """NFC, whitespace collapsed, trimmed. None when the result is empty, too long, or holds a NUL (EUR-RET-4221)."""
    if "\x00" in text:
        return None
    cleaned = _SPACE.sub(" ", unicodedata.normalize("NFC", text)).strip()
    if not cleaned or len(cleaned) > MAX_QUERY_CHARS:
        return None
    return cleaned


def query_words(text: str) -> list[str]:
    """The words the question LOOKS FOR: lower case, no stop words, each once, in order, at most 32.

    A word the question excludes (`-leave`, the web-search syntax the strict pass understands) is not one of them, so
    the relaxed pass and the snippet never go looking for what the person asked to leave out."""
    seen: dict[str, None] = {}
    for token in text.lower().split():
        if token.startswith("-"):
            continue
        for w in _WORD.findall(token):
            if w not in ENGLISH_STOP_WORDS:
                seen.setdefault(w, None)
    return list(seen)[:MAX_RELAXED_WORDS]


def relaxed_query(text: str) -> str | None:
    """'leave | days | employees' for to_tsquery, or None when the question has no word worth matching on its own."""
    words = query_words(text)
    return " | ".join(words) if words else None


def strict_query(text: str) -> str | None:
    """The text for `websearch_to_tsquery`, or None when it has nothing to look FOR.

    "-leave -days" alone would make PostgreSQL match every chunk without those words, all with rank 0, and fill the
    keyword channel with unrelated chunks; such a question is left to the meaning search."""
    return text if query_words(text) else None
