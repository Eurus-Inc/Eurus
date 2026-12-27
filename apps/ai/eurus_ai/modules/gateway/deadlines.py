"""Time limits for every model call (rule G5; MBD §12.13.1 per purpose, §5.9.5 Table B per class; decision D-6d).

Three clocks for a stream, the idea DocsGPT's model layer uses:
  - first token: from opening the stream to the first piece of answer (text or tool call);
  - idle: the longest gap between two pieces. Reasoning pieces keep this clock alive, but not the first-token clock,
    so a model that "thinks" for ever without answering still runs out of first-token time;
  - total: the whole call.
The purpose table wins (it is the MBD's detailed section); a purpose with no row uses its class's Table B row. A caller
may lower a limit for one call, never raise it.
"""

import fnmatch
import logging
from dataclasses import dataclass

from .errors import invalid
from .types import ModelClass, Timeouts

log = logging.getLogger("eurus_ai.gateway")


@dataclass(frozen=True, slots=True)
class Limits:
    first_token_s: float | None
    idle_s: float | None
    total_s: float


def _l(first: float | None, idle: float | None, total: float) -> Limits:
    return Limits(first, idle, total)


# MBD §12.13.1, in seconds. Checked in order; the first matching glob wins.
PURPOSE_LIMITS: tuple[tuple[str, Limits], ...] = (
    ("intent.classify", _l(None, None, 1.5)),
    ("request.categorize", _l(None, None, 1.5)),
    ("query.rewrite", _l(None, None, 4)),
    ("query.clarify", _l(None, None, 4)),
    ("route.decide", _l(None, None, 4)),
    ("util.*", _l(None, None, 4)),
    ("answer.*", _l(20, 30, 180)),
    ("agent.step", _l(30, 45, 300)),
    ("sql.*", _l(None, None, 30)),
    ("kg.text_to_cypher", _l(None, None, 30)),
    ("wf.jsonata", _l(None, None, 30)),
    ("wf.design", _l(60, 60, 600)),
    ("ingest.embed", _l(None, None, 30)),
    ("retrieve.embed_query", _l(None, None, 30)),
    ("summarize.*", _l(60, 60, 600)),
    ("ingest.*", _l(60, 60, 600)),
    ("kg.extract", _l(60, 60, 600)),
    ("eval.*", _l(60, 60, 600)),
)

# MBD §5.9.5 Table B, by class, for purposes with no row above.
CLASS_LIMITS: dict[ModelClass, Limits] = {
    ModelClass.CHAT_FAST: _l(8, 30, 60),
    ModelClass.CLASSIFY: _l(5, 30, 15),
    ModelClass.CHAT_STANDARD: _l(20, 60, 180),
    ModelClass.VISION: _l(20, 60, 180),
    ModelClass.CHAT_FRONTIER: _l(30, 60, 300),
    ModelClass.REASONING: _l(120, 120, 600),
    ModelClass.JUDGE: _l(30, 60, 180),
    ModelClass.EMBED_DEFAULT: _l(None, None, 30),
    ModelClass.EMBED_MULTILINGUAL: _l(None, None, 30),
    ModelClass.RERANK_DEFAULT: _l(None, None, 5),
    ModelClass.OCR: _l(None, None, 120),
}

_warned: set[str] = set()


def limits_for(
    purpose: str, model_class: ModelClass, overrides: dict[str, dict[str, int]], caller: Timeouts | None = None
) -> Limits:
    """The limits of one call: purpose row (with configured overrides), else class row, then the caller's lowering."""
    base: Limits | None = None
    for pattern, limits in PURPOSE_LIMITS:
        if fnmatch.fnmatchcase(purpose, pattern):
            base = limits
            break
    for pattern, ms in overrides.items():
        if fnmatch.fnmatchcase(purpose, pattern):
            start = base or CLASS_LIMITS[model_class]
            base = Limits(
                ms["firstTokenMs"] / 1000 if "firstTokenMs" in ms else start.first_token_s,
                ms["idleMs"] / 1000 if "idleMs" in ms else start.idle_s,
                ms["totalMs"] / 1000 if "totalMs" in ms else start.total_s,
            )
            break
    if base is None:
        if purpose not in _warned:
            _warned.add(purpose)
            log.warning("purpose %s has no time-limit row; using the %s class limits", purpose, model_class.value)
        base = CLASS_LIMITS[model_class]
    if caller is None:
        return base
    return Limits(
        _lower("first-token", base.first_token_s, caller.first_token_ms),
        _lower("idle", base.idle_s, caller.idle_ms),
        _lower("total", base.total_s, caller.total_ms),  # type: ignore[arg-type]
    )


def _lower(name: str, current: float | None, wanted_ms: int | None) -> float | None:
    if wanted_ms is None:
        return current
    wanted = wanted_ms / 1000
    if wanted <= 0 or (current is not None and wanted > current):
        raise invalid(f"the {name} limit may only be lowered (asked {wanted_ms} ms)")
    return wanted
