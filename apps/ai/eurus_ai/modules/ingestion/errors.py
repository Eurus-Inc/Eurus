"""Ingestion's failure codes and how a failure travels (step 7 design, section 13; decisions D-7j, D-7k).

Two kinds of failure:
  - PERMANENT: the file itself is the problem (a password, a scan, too many pages). Retrying cannot help, so the
    document fails at once with a precise code (`Failure`, returned by compute and written by apply).
  - TRANSIENT: something around the file failed (the object store, the embedding provider, the database). The run
    raises `TransientError`; the outbox retries it with back-off. Only the LAST delivery attempt turns a transient
    problem into a `failed` answer, with the transient code, so a person never waits 30 minutes for the control
    plane's vague "stuck" code.

Codes start at EUR-ING-1001 (D-7k): the control plane already uses EUR-ING-1000 as its fallback. Exception text never
reaches events or the processing log: only the code and a fixed message.
"""

from dataclasses import dataclass
from typing import Literal

Step = Literal["fetch", "parse", "chunk", "embed", "write"]

# code -> (step, fixed message). Every code here is registered in contracts/errors.json (a test checks it).
CODES: dict[str, tuple[Step, str]] = {
    "EUR-ING-1001": ("fetch", "The stored file is missing"),
    "EUR-ING-1002": ("fetch", "The file's storage key does not belong to this organization"),
    "EUR-ING-1003": ("fetch", "The file is larger than the limit"),
    "EUR-ING-1004": ("fetch", "The file store did not answer"),
    "EUR-ING-1005": ("parse", "The file's content is not a supported document type"),
    "EUR-ING-1006": ("parse", "The text is not valid UTF-8"),
    "EUR-ING-1007": ("parse", "The document has no text"),
    "EUR-ING-1008": ("parse", "Parsing took longer than its time limit"),
    "EUR-ING-1009": ("parse", "Parsing ran out of memory or crashed"),
    "EUR-ING-1010": ("parse", "The PDF needs a password"),
    "EUR-ING-1011": ("parse", "The PDF is damaged and cannot be opened"),
    "EUR-ING-1012": ("parse", "The PDF has no text layer (a scan; OCR is not available yet)"),
    "EUR-ING-1013": ("parse", "The PDF has more pages than the limit"),
    "EUR-ING-1014": ("parse", "The document has more text than the limit"),
    "EUR-ING-1015": ("parse", "The PDF's text is unreadable (fonts without a character map)"),
    "EUR-ING-1016": ("chunk", "The document gives more chunks than the limit"),
    "EUR-ING-1017": ("embed", "The embedding service was unavailable"),
    "EUR-ING-1018": ("embed", "The embedding service refused the input"),
    "EUR-ING-1019": ("write", "The index could not be written"),
}
# The read-only API's "not found" (job or document of this tenant).
NOT_FOUND = "EUR-ING-1404"


@dataclass(frozen=True, slots=True)
class Failure:
    """A document that cannot be indexed, with the code and the step (the failed.v1 event's fields)."""

    code: str
    step: Step

    @classmethod
    def of(cls, code: str) -> "Failure":
        return cls(code, CODES[code][0])

    @property
    def message(self) -> str:
        return CODES[self.code][1]


class PermanentFailure(Exception):
    """Raised inside a stage when the document can never be indexed; the run turns it into a `Failure`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.failure = Failure.of(code)


class TransientError(Exception):
    """Something around the document failed and may work later. `code` is what the LAST attempt answers."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
