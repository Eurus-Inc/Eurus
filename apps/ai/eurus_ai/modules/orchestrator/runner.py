"""The turn runner: the part of the engine that produces an answer, behind one small interface (decision 0020).

Every surface's turn goes through the same runner. The entry layer is built before the answer pipeline (step 9 pieces
9.1 to 9.4), so the runner installed today is a placeholder that says so honestly instead of inventing an answer. The
real pipeline (retrieve, assemble sources, stream the grounded answer, cite) replaces it without any change to the
entry points; tests install their own runner the same way.

A runner's contract:
  - it writes to the turn's log through `turn.emit`, `turn.complete` and `turn.fail`, and nothing else;
  - it starts with `turn.started` and ends with exactly one terminal event;
  - it reads `turn.policy` for what it may do (sources only, no tools, today) and never changes it;
  - it may be cancelled at any await (Stop, a client that left with cancel-on-disconnect, the hard timeout); the front
    door then writes the terminal event for it.
"""

from typing import Protocol

from . import errors
from .live import LiveTurn
from .turns import TURN_STARTED


class TurnRunner(Protocol):
    async def run(self, turn: LiveTurn) -> None: ...


def started_payload(turn: LiveTurn) -> dict:
    """`turn.started` (MBD §17.5.7). The message ids and the assistant version come from the conversation store once
    begin is wired (piece 9.4); until then they are null."""
    return {
        "turnId": turn.turn_id,
        "conversationId": turn.request.conversation_id,
        "surface": str(turn.policy.surface),
        "userMessageId": None,
        "assistantMessageId": None,
        "assistantVersion": None,
        "variantIndex": None,
    }


class PlaceholderRunner:
    """Starts the turn, then ends it with EUR-CHAT-5030 "Answering is not available on this server yet"."""

    async def run(self, turn: LiveTurn) -> None:
        turn.emit(TURN_STARTED, started_payload(turn))
        turn.fail(errors.not_built())
