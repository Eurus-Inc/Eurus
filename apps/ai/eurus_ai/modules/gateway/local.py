"""The `local` provider: deterministic, offline, no keys. It exists so the whole pipeline can be tested without a
model provider and so evaluation has a stable baseline. It is not a language model.

embed: hashed bag-of-words vectors (256 dimensions, L2-normalised), so texts that share words score higher.
chat:  extractive. It reads the numbered sources in the prompt and streams the sentences that best match the
       question, each followed by its [n] marker; with no matching sentence it says it cannot answer.
"""

import hashlib
import math
import re
from collections.abc import AsyncIterator

from .types import ChatDelta, EmbedResult, Message, Usage

DIMENSIONS = 256
STOPWORDS = frozenset(
    "a an and are as at be but by can do does for from had has have how i if in into is it its me my no not of on or "
    "our she so than that the their them then there these they this to was we were what when where which who why will "
    "with would you your".split()
)
_WORD = re.compile(r"[a-z0-9]+")
_SOURCE = re.compile(r'<source n="(\d+)"[^>]*>(.*?)</source>', re.S)
_QUESTION = re.compile(r"<question>(.*?)</question>", re.S)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
NO_ANSWER = "I cannot answer this from the available sources."


def words(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in STOPWORDS:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def embed_text(text: str) -> list[float]:
    vec = [0.0] * DIMENSIONS
    for w in words(text):
        h = hashlib.blake2b(w.encode(), digest_size=8).digest()
        n = int.from_bytes(h, "big")
        vec[n % DIMENSIONS] += 1.0 if (n >> 63) & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm else vec


class LocalProvider:
    name = "local"

    async def embed(self, model: str, texts: list[str]) -> EmbedResult:
        tokens = sum(len(words(t)) for t in texts)
        return EmbedResult([embed_text(t) for t in texts], model, DIMENSIONS, Usage(input_tokens=tokens))

    async def chat_stream(self, model: str, messages: list[Message], max_tokens: int) -> AsyncIterator[ChatDelta]:
        prompt = "\n".join(m.content for m in messages)
        answer = self._answer(prompt)
        pieces = re.findall(r"\S+\s*", answer)
        for piece in pieces:
            yield ChatDelta(text=piece)
        yield ChatDelta(usage=Usage(input_tokens=len(words(prompt)), output_tokens=len(pieces)), model=model)

    @staticmethod
    def _answer(prompt: str) -> str:
        q = _QUESTION.search(prompt)
        question_terms = set(words(q.group(1))) if q else set()
        scored: list[tuple[float, int, int, str]] = []
        for src in _SOURCE.finditer(prompt):
            n = int(src.group(1))
            for i, sentence in enumerate(s.strip() for s in _SENTENCE.split(src.group(2))):
                if len(sentence) < 8:
                    continue
                overlap = len(question_terms & set(words(sentence)))
                if overlap:
                    scored.append((overlap / math.sqrt(len(set(words(sentence))) or 1), n, i, sentence))
        if not scored:
            return NO_ANSWER
        best = sorted(scored, key=lambda s: (-s[0], s[1], s[2]))[:2]
        best.sort(key=lambda s: (s[1], s[2]))
        return " ".join(f"{s[3].rstrip('.')} [{s[1]}]." for s in best)
