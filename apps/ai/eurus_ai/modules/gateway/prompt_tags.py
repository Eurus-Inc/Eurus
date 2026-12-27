"""The prompt-tag contract between the orchestrator and the `local` provider (decision D-6m).

The `local` provider answers by reading the numbered sources and the question out of the prompt. That only works if the
orchestrator writes them with these tags. Before this module the tags were an unwritten agreement, and a template change
made `local` quietly answer "cannot answer". The orchestrator (step 9) and the prompt templates (step 13) build their
blocks with these helpers, and a test there checks `local` still finds every source and the question.
"""

import html
import re

SOURCE_TAG = "source"
QUESTION_TAG = "question"

SOURCE_PATTERN = re.compile(rf'<{SOURCE_TAG} n="(\d+)"[^>]*>(.*?)</{SOURCE_TAG}>', re.S)
QUESTION_PATTERN = re.compile(rf"<{QUESTION_TAG}>(.*?)</{QUESTION_TAG}>", re.S)


def source_block(n: int, text: str) -> str:
    """One numbered source. The text is escaped, so a document can never close the tag early."""
    return f'<{SOURCE_TAG} n="{n}">{html.escape(text, quote=False)}</{SOURCE_TAG}>'


def question_block(text: str) -> str:
    return f"<{QUESTION_TAG}>{html.escape(text, quote=False)}</{QUESTION_TAG}>"


def read_sources(prompt: str) -> list[tuple[int, str]]:
    return [(int(n), html.unescape(body)) for n, body in SOURCE_PATTERN.findall(prompt)]


def read_question(prompt: str) -> str | None:
    m = QUESTION_PATTERN.search(prompt)
    return html.unescape(m.group(1)) if m else None
