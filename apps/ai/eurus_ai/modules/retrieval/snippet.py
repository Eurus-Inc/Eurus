"""A short plain-text extract of a chunk for the search route (step 8 design, section 13.2; decision D-8s).

At most 300 characters, whitespace collapsed, around the first place where a word of the question appears (a
dense-only hit may contain none: then the start). Cut at spaces, with "…" where text was left out. Never HTML: whoever
shows it escapes it (rule R13). Highlight offsets wait for the search screen (step 17).
"""

import re
from collections.abc import Sequence

MAX_SNIPPET_CHARS = 300
MAX_WORDS = 32  # the question's words looked for; one pattern for all of them, built once per call
_SPACE = re.compile(r"\s+")
ELLIPSIS = "…"


def snippet(content: str, words: Sequence[str], limit: int = MAX_SNIPPET_CHARS) -> str:
    text = _SPACE.sub(" ", content).strip()
    if len(text) <= limit:
        return text
    wanted = [re.escape(w.lower()) for w in words[:MAX_WORDS] if len(w) >= 2]
    hit = -1
    if wanted:
        # One search over the text for any of the words, as whole words: the cost does not grow with the question.
        m = re.compile(r"(?<![^\W_])(?:" + "|".join(wanted) + r")(?![^\W_])").search(text.lower())
        hit = m.start() if m else -1
    # Leave about a third of the room before the word, so it is read with what leads up to it.
    start = 0 if hit < 0 else max(0, hit - limit // 3)
    if start > 0:
        space = text.find(" ", start)
        start = space + 1 if 0 <= space < hit else start
    end = start + limit - (len(ELLIPSIS) if start > 0 else 0)
    if end < len(text):
        end -= len(ELLIPSIS)
        space = text.rfind(" ", start, end + 1)
        if space > start:
            end = space
    body = text[start:end].strip()
    return (ELLIPSIS if start > 0 else "") + body + (ELLIPSIS if end < len(text) else "")
