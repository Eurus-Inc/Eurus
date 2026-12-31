"""The orchestrator's error codes for the entry layer (decision 0020). The chassis's EUR-API codes cover the rest.

Before a stream starts, a refusal is a plain problem+json reply with its HTTP status. After it starts, the same problem
travels as the stream's last event (`error`), because the HTTP status line has already been sent.
"""

from eurus_ai.chassis.errors import Problem

QUESTION_EMPTY = "EUR-CHAT-4001"
QUESTION_TOO_LONG = "EUR-CHAT-4002"
SURFACE_REFUSED = "EUR-CHAT-4031"
NOT_FOUND = "EUR-CHAT-4041"
BUSY = "EUR-CHAT-4091"
USER_LIMIT = "EUR-CHAT-4291"
TENANT_LIMIT = "EUR-CHAT-4294"
SESSION_QUEUE_FULL = "EUR-CHAT-4293"
NOT_BUILT = "EUR-CHAT-5030"
HARD_TIMEOUT = "EUR-CHAT-5040"
UNEXPECTED = "EUR-API-0500"


def question_empty() -> Problem:
    return Problem(400, QUESTION_EMPTY, "The question is empty")


def question_too_long(limit: int) -> Problem:
    return Problem(400, QUESTION_TOO_LONG, f"The question is longer than {limit} characters")


def surface_refused(detail: str) -> Problem:
    return Problem(403, SURFACE_REFUSED, detail)


def not_found() -> Problem:
    """Also for a turn that exists but belongs to someone else: saying "not yours" would confirm it exists."""
    return Problem(404, NOT_FOUND, "This turn is not available; it may have ended too long ago")


def busy(active_turn_id: str) -> Problem:
    return Problem(
        409,
        BUSY,
        "An answer is already being written in this conversation",
        extensions={"activeTurnId": active_turn_id},
    )


def user_limit() -> Problem:
    return Problem(429, USER_LIMIT, "You have too many answers being written at once", retry_after_seconds=5)


def tenant_limit() -> Problem:
    """Your organization is using its whole share of this server; others are not affected."""
    return Problem(
        429, TENANT_LIMIT, "Your organization has too many answers being written at once", retry_after_seconds=2
    )


def session_queue_full() -> Problem:
    return Problem(429, SESSION_QUEUE_FULL, "Too many messages are waiting for an answer", retry_after_seconds=10)


def not_built() -> Problem:
    """The placeholder runner's answer: honest about the missing pipeline rather than inventing a reply."""
    return Problem(503, NOT_BUILT, "Answering is not available on this server yet")


def hard_timeout() -> Problem:
    return Problem(504, HARD_TIMEOUT, "The answer took too long and was stopped")


def unexpected() -> Problem:
    return Problem(500, UNEXPECTED, "Something went wrong while answering")
