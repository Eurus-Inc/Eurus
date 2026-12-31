"""Splitting a long Markdown answer into messages a channel accepts, without breaking its formatting (decision 0020).

A messaging channel caps the length of one message (SMS a few hundred characters, WhatsApp a few thousand). Cutting
an answer at the limit would break what Markdown keeps together. So a cut:
  - prefers a line break, then a space;
  - never falls inside an inline code span or between a link's "[" and its ")";
  - inside a fenced code block, closes the fence and reopens it (same language tag) in the next message;
  - moves a whole table to the next message when it fits there, otherwise cuts between rows and repeats the header;
and every part of a split answer ends with "(1/3)", "(2/3)", ... so the reader knows more is coming.

`measure` is how the channel counts length (code points by default; some platforms count UTF-16 units).
"""

import re
from collections.abc import Callable

# Room kept for the " (12/12)" marker at the end of each part (with room for a channel that escapes the brackets).
INDICATOR_RESERVE = 12

_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*){1,}\|?\s*$")
_FENCE_RUN = re.compile(r"`{3,}")


# ------------------------------------------------------------------------------------------- fences


def is_fence_delimiter(line: str) -> bool:
    """True when `line` opens or closes a ``` fence. A backtick after the run makes it inline code, not a fence."""
    return line.startswith("```") and "`" not in line.lstrip("`")


def fence_run(opener: str) -> str:
    """The backtick run of an open fence (what closes it)."""
    return opener[: len(opener) - len(opener.lstrip("`"))]


def fence_step(line: str, opener: str | None) -> str | None:
    """The fence state after `line`: the open fence (backtick run + language tag), or None outside one. Only a run at
    least as long as the opener's closes it, so a ```bash line inside a ````markdown block is content."""
    run = _FENCE_RUN.match(line)
    if not run:
        return opener
    if opener is None:
        return run.group() + (line[run.end() :].split() or [""])[0] if is_fence_delimiter(line) else None
    return None if len(run.group()) >= len(fence_run(opener)) and is_fence_delimiter(line) else opener


def fence_opener_after(text: str, opener: str | None = None) -> str | None:
    """The open fence after walking `text` from the state `opener`."""
    for line in text.split("\n"):
        opener = fence_step(line.strip(), opener)
    return opener


def longest_fence_run(text: str) -> int:
    """The longest line-leading backtick run (at least 3): the most a part may need to close a fence."""
    return max((len(m.group(1)) for m in re.finditer(r"^[ \t]*(`{3,})", text, re.MULTILINE)), default=3)


def _after_carried_fence_close(text: str, carry: str) -> str | None:
    """The text after its first line when that line closes the fence carried over from the previous part (whose own
    closing line already ended it), else None. Reopening the fence only to close it would send an empty block."""
    first, _, rest = text.lstrip("\n").partition("\n")
    closes = not first.strip().strip("`") and fence_step(first.strip(), carry) is None
    return rest.lstrip("\n") if closes else None


def _before_trailing_fence_open(text: str, carry: str | None = None) -> str | None:
    """`text` without its last line when a fence opens on that line, else None: closing that opener at once would
    send an empty code block."""
    head, _, last = text.rstrip().rpartition("\n")
    opens = head.strip() and fence_step(last.strip(), None) and fence_opener_after(head, carry) is None
    return head.rstrip("\n") if opens else None


# ------------------------------------------------------------------------------------------- tables


def _is_table_row(line: str) -> bool:
    return "|" in line.strip()


def _table_header_above(lines: list[str], i: int) -> int:
    """The index of the header row of the pipe table that holds `lines[i]`, else -1."""
    while i >= 1 and _is_table_row(lines[i]):
        if _TABLE_SEPARATOR.match(lines[i]) and _is_table_row(lines[i - 1]):
            return i - 1
        i -= 1
    return -1


def _split_inside_table(head: str, tail: str) -> bool:
    return _is_table_row(head.rstrip("\n").rsplit("\n", 1)[-1]) and _is_table_row(tail.lstrip().split("\n", 1)[0])


def _table_row_start(text: str, split_at: int) -> int:
    """Moves a cut that falls inside a table row back to the start of that row, so a cell is never cut."""
    newline = text.rfind("\n", 0, split_at)
    if newline < 1 or text[split_at : split_at + 1] in ("\n", ""):
        return split_at
    line_end = text.find("\n", split_at)
    lines = text[: line_end if line_end >= 0 else len(text)].split("\n")
    return newline if _table_header_above(lines, len(lines) - 1) >= 0 else split_at


def _table_rollback_point(text: str, split_at: int, fits: Callable[[str], bool]) -> int:
    """When the cut falls inside a table that fits whole in a fresh part, the start of its header, so the table moves
    intact; else the cut unchanged."""
    if not _split_inside_table(text[:split_at], text[split_at:]):
        return split_at
    head_lines = text[:split_at].split("\n")
    lines = head_lines + [text[split_at:].lstrip().split("\n", 1)[0]]
    header = _table_header_above(lines, len(lines) - 1)
    if header <= 0:
        return split_at
    start = len("\n".join(lines[:header])) + 1
    if header >= len(head_lines) - 2:  # a header (and separator) with no rows never ends a part
        return start
    end = start
    for line in text[start:].split("\n"):
        if not _is_table_row(line):
            break
        end += len(line) + 1
    return start if fits(text[start:end].rstrip("\n")) else split_at


def _table_header_to_repeat(chunk: str, rest: str, max_units: int, measure: Callable[[str], int]) -> str | None:
    """The header and separator lines to put in front of the next part when this one ended inside a table; None when
    it did not, or when the header alone is too long to repeat."""
    if not _split_inside_table(chunk, rest):
        return None
    lines = chunk.rstrip("\n").split("\n")
    header = _table_header_above(lines, len(lines) - 1)
    if header < 0:
        return None
    block = f"{lines[header]}\n{lines[header + 1]}"
    return block if measure(block) <= max_units else None


def _next_table_header(body, chunk, mid_line, carried, remaining, limit, measure):
    """The header to repeat in the next part, ignoring the tail of a line cut by the previous split."""
    if mid_line:
        chunk = body.partition("\n")[2]
        if (
            carried
            and _is_table_row(remaining.partition("\n")[0])
            and all(_is_table_row(line) for line in chunk.splitlines())
        ):
            return carried
    return _table_header_to_repeat(chunk, remaining, limit, measure)


# ------------------------------------------------------------------------------------------- links and lengths


def _open_link_bracket(text: str) -> int:
    """The index of the "[" of a Markdown link still open at the end of `text`, else -1. Escaped brackets are text."""
    if "[" not in text:
        return -1
    i, open_at, in_dest = 0, -1, False
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if in_dest:
            if ch == ")":
                in_dest = False
                open_at = -1
        elif ch == "[":
            if open_at < 0:
                open_at = i
        elif ch == "]":
            if open_at >= 0 and text.startswith("(", i + 1):
                in_dest = True
                i += 1
            else:
                open_at = -1
        i += 1
    return open_at


def _units_to_code_points(s: str, budget: int, measure: Callable[[str], int]) -> int:
    """The largest n with measure(s[:n]) <= budget (binary search), for channels that do not count code points."""
    if measure(s) <= budget:
        return len(s)
    lo, hi = 0, len(s)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure(s[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return lo


# ------------------------------------------------------------------------------------------- the split


def split_message(content: str, max_length: int = 4096, measure: Callable[[str], int] | None = None) -> list[str]:
    """`content` as parts of at most `max_length` units each (see the module text for the rules)."""
    measure = measure or len
    if measure(content) <= max_length:
        return [content]
    close_reserve = 1 + longest_fence_run(content)  # "\n" + the longest run a part may have to close
    parts: list[str] = []
    remaining = content
    carry: str | None = None  # the fence left open by the previous part
    carry_header: str | None = None  # the table header to repeat when the previous part ended inside a table
    mid_line = False  # `remaining` starts with the tail of a line the previous cut went through
    while remaining:
        prefix = f"{carry}\n" if carry is not None else ""
        if carry_header:
            prefix = f"{carry_header}\n"
        headroom = max_length - INDICATOR_RESERVE - measure(prefix) - close_reserve
        if headroom < 1:
            headroom = max(1, max_length // 2)  # a tiny limit must still make progress
        if measure(prefix) + measure(remaining) <= max_length - INDICATOR_RESERVE:
            still_open = fence_opener_after(remaining, carry) if carry is not None else None
            close = f"\n{fence_run(still_open)}" if still_open is not None else ""
            if not close or measure(prefix) + measure(remaining) + len(close) <= max_length - INDICATOR_RESERVE:
                parts.append(prefix + remaining + close)
                break
        limit = _units_to_code_points(remaining, headroom, measure) if measure is not len else headroom
        region = remaining[:limit]
        split_at = region.rfind("\n")
        if split_at < limit // 2:
            split_at = region.rfind(" ")
        if split_at < 1:
            split_at = max(1, limit)  # at least one character, or a tiny limit would never shrink `remaining`
        # Not inside an inline code span, not inside an open link. Moving away from one may land in the other, so
        # repeat until neither moves the cut; each move makes it strictly smaller, so this ends.
        while True:
            candidate = remaining[:split_at]
            moved = False
            if (candidate.count("`") - candidate.count("\\`")) % 2 == 1:
                last_bt = candidate.rfind("`")
                while last_bt > 0 and candidate[last_bt - 1] == "\\":
                    last_bt = candidate.rfind("`", 0, last_bt)
                if last_bt > 0:
                    safe = max(candidate.rfind(" ", 0, last_bt), candidate.rfind("\n", 0, last_bt))
                    if safe > limit // 4:
                        split_at, moved = safe, True
            bracket = _open_link_bracket(candidate)
            if bracket > 0:
                safe = max(candidate.rfind(" ", 0, bracket), candidate.rfind("\n", 0, bracket))
                if safe > limit // 4:
                    split_at, moved = safe, True
            if not moved:
                break
        # Tables (pipes inside a code block are not a table).
        if fence_opener_after(remaining[:split_at], carry) is None:
            if carry_header:
                row_start = _table_row_start(prefix + remaining, len(prefix) + split_at) - len(prefix)
                split_at = row_start if row_start >= 1 else split_at
            else:
                split_at = _table_row_start(remaining, split_at)
            split_at = _table_rollback_point(
                remaining, split_at, lambda t: measure(t) <= max_length - INDICATOR_RESERVE
            )
        head = _before_trailing_fence_open(remaining[:split_at], carry)
        split_at = split_at if head is None else len(head)
        body = remaining[:split_at]
        rest = remaining[split_at:]
        full = prefix + body
        carry = fence_opener_after(body, carry)
        # Inside a code block the next part starts with code: keep its indentation, drop only the line breaks.
        remaining = rest.lstrip("\n") if carry is not None else rest.lstrip()
        # A blank line ends a table, even when the cut falls between its two line breaks.
        boundary = rest[: len(rest) - len(remaining)]
        breaks = boundary.count("\n") + body.endswith("\n")
        carry_header = (
            None
            if carry is not None or breaks > 1
            else _next_table_header(body, full, mid_line, carry_header, remaining, max_length // 4, measure)
        )
        mid_line = not breaks
        parts.append(f"{full}\n{fence_run(carry)}" if carry is not None else full)
        if carry is not None and not mid_line:
            after = _after_carried_fence_close(remaining, carry)
            if after is not None:
                carry, remaining = None, after
    if len(parts) > 1:
        parts = [f"{part}{_marker_gap(part)}({i + 1}/{len(parts)})" for i, part in enumerate(parts)]
    return parts


def _marker_gap(part: str) -> str:
    """A part that ends with a closing fence gets its marker on a line of its own: text after a closing fence would
    stop it closing the code block (CommonMark allows only blanks there)."""
    last = part.rsplit("\n", 1)[-1].strip()
    return "\n" if last.startswith(("```", "~~~")) else " "
