"""Checks a request against a deployment's capability profile (MBD §12.5, ADR-252; decision D-6k).

Two outcomes for anything a deployment cannot do:
  - DROP it with a translation note ("<field> <action>: <reason>"), when dropping keeps the call meaningful, as for
    sampling parameters on a model that does not take them. A note never fails a request (MBD §12.6.6);
  - REFUSE it, when the answer would be wrong without it: tools, JSON-schema output, images (EUR-LLM-0002), or a request
    larger than the context window (EUR-LLM-0009), before any provider is called.
"""

from .estimate import estimate_input
from .types import ChatRequest, Deployment


def check_chat(req: ChatRequest, dep: Deployment) -> tuple[list[str], str | None, int]:
    """(translation notes, refusal reason or None, output tokens to ask for)."""
    p = dep.profile
    notes: list[str] = []
    if req.tools and not p.tools:
        return notes, "capability", 0
    if req.response_format == "json_schema" and p.structured_output == "none":
        return notes, "capability", 0
    if req.has_media and not p.vision:
        return notes, "capability", 0
    g = req.generation
    if not p.sampling:
        if g.temperature is not None:
            notes.append("generation.temperature dropped: deployment does not accept sampling parameters")
        if g.top_p is not None:
            notes.append("generation.topP dropped: deployment does not accept sampling parameters")
    if g.reasoning_effort != "auto" and not p.reasoning:
        notes.append("generation.reasoningEffort dropped: deployment has no reasoning control")
    output = g.max_output_tokens
    if output > p.max_output_tokens:
        notes.append(f"generation.maxOutputTokens clamped: deployment allows at most {p.max_output_tokens}")
        output = p.max_output_tokens
    if estimate_input(req) + output > p.max_input_tokens:
        return notes, "context_length", 0
    return notes, None, output
