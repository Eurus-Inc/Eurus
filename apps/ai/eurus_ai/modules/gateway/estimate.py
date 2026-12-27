"""Token estimates, for the step 6 context check and for usage when a provider reports no count (decision D-6l).

MBD §12.3.9: use the provider's counter where one exists, otherwise ceil(chars / 3.5). Step 6 has no tokenizer
library; real adapters bring provider counts at step 11, and their usage replaces these estimates.
"""

import json
import math

from .types import ChatRequest

CHARS_PER_TOKEN = 3.5


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


def estimate_input(req: ChatRequest) -> int:
    """Everything the model reads: system blocks, messages and tool definitions."""
    parts = [b.text for b in req.system] + [m.text for m in req.messages]
    parts += [json.dumps({"name": t.name, "description": t.description, "schema": t.input_schema}) for t in req.tools]
    return sum(estimate_tokens(p) for p in parts)
