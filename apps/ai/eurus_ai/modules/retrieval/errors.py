"""Retrieval's error codes (step 8 design, section 14.3; decision D-8n), with the MBD's own numbers.

The chassis's codes cover the rest: EUR-API-0400 (other validation), 0401 and 0403 (token, role), 0503 (database or pool
unavailable) and 0500 (the second-defence check found a row outside the scope: a bug).
"""

from eurus_ai.chassis.errors import Problem

QUERY_INVALID = "EUR-RET-4221"
OPTION_UNAVAILABLE = "EUR-RET-4222"
FILTER_INVALID = "EUR-RET-4223"
NOTHING_EMBEDDABLE = "EUR-RET-0503"
DEADLINE = "EUR-RET-5041"


def query_invalid(detail: str) -> Problem:
    return Problem(422, QUERY_INVALID, detail)


def option_unavailable(detail: str) -> Problem:
    return Problem(422, OPTION_UNAVAILABLE, detail)


def filter_invalid(detail: str) -> Problem:
    return Problem(422, FILTER_INVALID, detail)


def nothing_embeddable(retry_after_seconds: int | None) -> Problem:
    """Every requested dataset was skipped because the question could not be embedded in its space (FR-RET-008, §10.14).
    Never an empty answer: "I could not search" is not "nothing matches" (rule R6)."""
    return Problem(
        503,
        NOTHING_EMBEDDABLE,
        "None of the requested datasets could be searched right now",
        retry_after_seconds=retry_after_seconds,
    )


def deadline_exceeded() -> Problem:
    return Problem(504, DEADLINE, "The search did not finish in time")
