"""One turn while it runs: an append-only event log that every delivery reads (decision 0020).

The turn's task is the only writer. Readers (an SSE stream, a reconnecting client, a messaging delivery, a caller
waiting for the result) never slow it down: the task appends and moves on, and each reader catches up at its own pace.
A client that leaves stops reading; the turn goes on and its answer is still saved (unless it asked to cancel on
disconnect). Exactly one terminal event (`turn.completed` or `error`) ends every log.
"""

import asyncio
import time
from typing import Literal

from eurus_ai.chassis.errors import Problem, problem_body
from eurus_ai.chassis.logging import current_request_id

from .policy import TurnPolicy
from .turns import (
    CITATION,
    DELTA,
    ERROR,
    RETRACT,
    TERMINAL_EVENTS,
    TURN_COMPLETED,
    Caller,
    TurnEvent,
    TurnRequest,
    TurnResult,
)

State = Literal["queued", "running", "done"]


class LiveTurn:
    def __init__(self, turn_id: str, caller: Caller, request: TurnRequest, policy: TurnPolicy) -> None:
        self.turn_id = turn_id
        self.caller = caller
        self.request = request
        self.policy = policy
        self.state: State = "queued"
        self.events: list[TurnEvent] = []
        self.task: asyncio.Task | None = None
        self.readers = 0
        # Why the turn was asked to stop ("user", "client_disconnected"); None while nobody asked.
        self.cancel_reason: str | None = None
        self.finished_at: float | None = None  # monotonic time of the terminal event
        self.counted_for_user = False  # the registry counted it against its person's limit (registry.py)
        # Replaced on every append: readers wait on the current one, and each append wakes all of them.
        self._wake = asyncio.Event()
        self._done = asyncio.Event()

    # ------------------------------------------------------------------ writing (the turn's task only)

    @property
    def terminal(self) -> bool:
        return self._done.is_set()

    def emit(self, name: str, data: dict) -> TurnEvent:
        if self.terminal:
            raise RuntimeError(f"turn {self.turn_id} has already ended")
        event = TurnEvent(len(self.events) + 1, name, data)
        self.events.append(event)
        if name in TERMINAL_EVENTS:
            self.state = "done"
            self.finished_at = time.monotonic()
            self._done.set()
        wake, self._wake = self._wake, asyncio.Event()
        wake.set()
        return event

    def complete(self, *, answer_status: str, finish_reason: str, no_answer_reason: str | None = None) -> TurnEvent:
        return self.emit(
            TURN_COMPLETED,
            {
                "turnId": self.turn_id,
                "answerStatus": answer_status,
                "finishReason": finish_reason,
                "noAnswerReason": no_answer_reason,
            },
        )

    def fail(self, problem: Problem) -> TurnEvent:
        body = problem_body(
            status=problem.status,
            code=problem.code,
            detail=problem.detail,
            instance=f"/api/v1/chat/turns/{self.turn_id}",
            request_id=current_request_id(),
            errors=problem.errors,
            retry_after_seconds=problem.retry_after_seconds,
            extensions=problem.extensions,
        )
        body.setdefault("retryable", False)
        return self.emit(ERROR, body)

    # ------------------------------------------------------------------ reading (any number of readers)

    def after(self, seq: int) -> list[TurnEvent]:
        """Every event after `seq` (0: all of them)."""
        return self.events[max(seq, 0) :]

    async def wait_after(self, seq: int, timeout_s: float) -> bool:
        """Waits until there is an event after `seq` or the turn has ended. False when `timeout_s` passed first (the
        SSE reader then sends a keep-alive). The wait is a timeout, never a cancel of the log."""
        if len(self.events) > seq or self.terminal:
            return True
        wake = self._wake
        try:
            await asyncio.wait_for(wake.wait(), timeout_s)
        except TimeoutError:
            return False
        return True

    async def wait_done(self) -> None:
        await self._done.wait()

    def result(self) -> TurnResult:
        """The ended turn in one object: the released text (or the retraction's replacement), the citations, and the
        problem when it failed."""
        text: list[str] = []
        citations: list[dict] = []
        for e in self.events:
            if e.name == DELTA:
                text.append(e.data.get("text", ""))
            elif e.name == CITATION:
                citations.append(e.data)
            elif e.name == RETRACT:
                text = [e.data.get("replacementText", "")]
                citations = []
        last = self.events[-1] if self.events else None
        if last is None or last.name != TURN_COMPLETED:
            return TurnResult(
                self.turn_id,
                self.policy.surface,
                "failed",
                None,
                None,
                "".join(text),
                tuple(citations),
                last.data if last is not None else None,
            )
        finish = last.data.get("finishReason")
        return TurnResult(
            self.turn_id,
            self.policy.surface,
            "cancelled" if finish == "cancelled" else "completed",
            last.data.get("answerStatus"),
            finish,
            "".join(text),
            tuple(citations),
        )
