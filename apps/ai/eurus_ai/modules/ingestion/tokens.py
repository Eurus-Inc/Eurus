"""Token counts for chunking (step 7 design, section 12.3; decision D-7m).

One seam: everything that sizes text calls `count`. In step 7 it is the same estimate the model gateway uses when a
provider gives no count (decision D-6l: ceil(characters / 3.5)). It over-counts English (about 4 characters per real
token), so a "512-token" chunk is about 450 real tokens: always on the safe side of a model's input limit. Step 11
replaces the body with a real tokenizer; the chunker does not change.

This file deliberately has no imports from other modules: it runs inside the parse child.
"""

import math

CHARS_PER_TOKEN = 3.5


def count(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


def chars_for(tokens: int) -> int:
    """The most characters that still count as `tokens` tokens."""
    return max(0, int(tokens * CHARS_PER_TOKEN))
