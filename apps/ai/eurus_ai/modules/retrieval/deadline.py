"""The search deadline: one moment by which the whole search must have answered (step 8 design, section 15.1).

Every part of a search asks this object how much time is left and takes at most that (or its own cap, if smaller):
the pool wait, the dataset read, the embedding call and the search statement. So the search answers by its deadline,
with results or with EUR-RET-5041, and nothing waits longer than the time left (rule R12).

A caller with its own deadline (the orchestrator, step 9, gives search 1,200 ms) passes it in; the search then keeps
the EARLIER of that and its own limit (EURUS_RETRIEVAL_TIMEOUT_MS). A caller can make the search shorter, never longer.
"""

import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Deadline:
    # A point on the monotonic clock (seconds), which never jumps when the wall clock is changed.
    at: float

    @classmethod
    def after_ms(cls, ms: int) -> "Deadline":
        return cls(time.monotonic() + ms / 1000)

    def earliest(self, other: "Deadline | None") -> "Deadline":
        return self if other is None or self.at <= other.at else other

    def left_s(self) -> float:
        return max(0.0, self.at - time.monotonic())

    def left_ms(self) -> int:
        return int(self.left_s() * 1000)

    def expired(self) -> bool:
        return time.monotonic() >= self.at

    def cap_ms(self, cap_ms: int, margin_ms: int = 0) -> int:
        """The time a step may take: the time left (minus a margin to answer in), at most `cap_ms`, at least 1 ms."""
        return max(1, min(cap_ms, self.left_ms() - margin_ms))
