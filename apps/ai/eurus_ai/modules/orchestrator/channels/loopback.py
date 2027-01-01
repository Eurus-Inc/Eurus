"""An in-memory channel adapter: the messaging entry point working end to end without a real platform (decision 0020).

Tests and local development use it to send a message in (`hub.receive("loopback", account, message)`) and to look at
what came out (`adapter.sent`). `script` makes the next sends fail in chosen ways, to exercise retries and give-ups.
"""

from collections import deque
from collections.abc import Callable, Iterable

from eurus_ai.chassis.ids import uuid7

from .base import ChannelAdapter, SendResult


class LoopbackAdapter(ChannelAdapter):
    channel = "loopback"

    def __init__(
        self,
        max_message_length: int = 4096,
        script: Iterable[SendResult | Exception] = (),
        measure: Callable[[str], int] | None = None,
    ) -> None:
        self.max_message_length = max_message_length
        if measure is not None:
            self.measure = measure
        self._script: deque[SendResult | Exception] = deque(script)
        self.connected = False
        self.attempts: list[tuple[str, str, str | None]] = []  # every send call: (chat id, content, reply to)
        self.sent: list[tuple[str, str, str | None]] = []  # only the ones that "arrived"

    def fail_next(self, *results: SendResult | Exception) -> None:
        self._script.extend(results)

    async def connect(self) -> bool:
        self.connected = True
        return True

    async def disconnect(self) -> None:
        self.connected = False

    async def send(self, chat_id: str, content: str, reply_to: str | None = None) -> SendResult:
        self.attempts.append((chat_id, content, reply_to))
        if self._script:
            outcome = self._script.popleft()
            if isinstance(outcome, Exception):
                raise outcome
            if outcome.success:
                self.sent.append((chat_id, content, reply_to))
            return outcome
        if self.measure(content) > self.max_message_length:
            return SendResult(False, error_kind="too_long")
        self.sent.append((chat_id, content, reply_to))
        return SendResult(True, message_id=uuid7())
