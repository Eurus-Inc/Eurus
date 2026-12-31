"""What enters and leaves the turn engine, the same for every surface (decision 0020).

A surface's entry point turns its own input (an HTTP body, a channel message, an evaluation case) into a TurnRequest
and names the Caller; the engine answers with a LiveTurn (live.py) whose events every delivery reads, and with a
TurnResult once it ends.
"""

import unicodedata
from dataclasses import dataclass, field
from typing import Literal

from eurus_ai.chassis.tenant import TenantContext

from . import errors
from .surfaces import Delivery, Surface

# The longest question accepted on any surface (MBD §17.5 wire limit). The conversation store applies the tenant's
# own, smaller limit when the turn is written (step 4).
MAX_QUESTION_CHARS = 32_000

# Event names of a turn (MBD §17.5.7). A client must ignore names it does not know, so later steps can add events.
TURN_STARTED = "turn.started"
STATUS = "status"
DELTA = "delta"
CITATION = "citation"
RETRACT = "retract"
TURN_COMPLETED = "turn.completed"
ERROR = "error"
TERMINAL_EVENTS = frozenset({TURN_COMPLETED, ERROR})


@dataclass(frozen=True, slots=True)
class Caller:
    """Who the turn acts for. `tenant` comes only from a checked token or from a channel binding our own code
    registered; never from a message or a body."""

    tenant: TenantContext
    user_id: str  # the token's subject, or the channel's sender reference for messaging
    roles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TurnRequest:
    surface: Surface
    text: str
    # The session a busy check applies to: one conversation, or one chat on a channel. None: no session (evaluation).
    session_key: str | None
    conversation_id: str | None = None
    # The caller's retry key (HTTP `Idempotency-Key`): a second request with the same key joins the running turn.
    idempotency_key: str | None = None
    locale: str | None = None
    timezone: str | None = None
    cancel_on_disconnect: bool = False
    delivery: Delivery | None = None  # None: the surface's default


@dataclass(frozen=True, slots=True)
class TurnEvent:
    seq: int  # 1, 2, 3 ... without gaps, per turn (MBD §21.11)
    name: str
    data: dict


@dataclass(frozen=True, slots=True)
class TurnResult:
    turn_id: str
    surface: Surface
    status: Literal["completed", "failed", "cancelled"]
    answer_status: str | None
    finish_reason: str | None
    text: str
    citations: tuple[dict, ...] = field(default_factory=tuple)
    problem: dict | None = None  # the `error` event's problem when status is "failed"


def clean_question(raw: str) -> str:
    """The question as the engine sees it: Unicode NFC, without surrounding blanks, never empty, never too long."""
    # Far too long before normalizing: refused at once, so a huge body never costs a normalization on the event loop.
    # (NFC can shorten a text, so the cheap check allows some slack and the exact one follows.)
    if len(raw) > 4 * MAX_QUESTION_CHARS:
        raise errors.question_too_long(MAX_QUESTION_CHARS)
    text = unicodedata.normalize("NFC", raw).strip()
    if not text:
        raise errors.question_empty()
    if len(text) > MAX_QUESTION_CHARS:
        raise errors.question_too_long(MAX_QUESTION_CHARS)
    return text
