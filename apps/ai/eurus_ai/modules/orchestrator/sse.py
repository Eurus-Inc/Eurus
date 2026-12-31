"""The streamed delivery: a turn's log as Server-Sent Events (MBD §17.5.7; decision 0020).

    retry: 3000                       once, at the start: how long a browser waits before reconnecting
    id: <turnId>:<seq>                every event, so a reconnect can say where it stopped (Last-Event-ID)
    event: <name>
    data: <one line of JSON>
    : ping                            after EURUS_ORCHESTRATOR_SSE_HEARTBEAT_SEC with nothing new, so proxies keep the
                                      connection open

The reader only reads. When the client leaves, Starlette cancels the reader; the turn goes on (its answer is still
saved), unless the request asked for `cancelOnDisconnect` and nobody else is reading.
"""

import json
from collections.abc import AsyncIterator

from .front_door import cancel_turn
from .live import LiveTurn
from .turns import TurnEvent

HEADERS = {"cache-control": "no-store", "x-accel-buffering": "no"}


def format_event(turn_id: str, event: TurnEvent) -> str:
    data = json.dumps(event.data, separators=(",", ":"), ensure_ascii=False)
    return f"id: {turn_id}:{event.seq}\nevent: {event.name}\ndata: {data}\n\n"


def parse_last_event_id(turn_id: str, header: str | None) -> int:
    """The sequence number a reconnecting client already has, from `Last-Event-ID: <turnId>:<seq>`. Anything else
    (absent, another turn's id, garbage) means "from the start": duplicates are better than a gap."""
    if not header:
        return 0
    tid, _, seq = header.strip().rpartition(":")
    # isdigit() alone also accepts digits like "²", which int() refuses; and a sequence number is never that long.
    if tid != turn_id or not (seq.isascii() and seq.isdigit()) or len(seq) > 9:
        return 0
    return int(seq)


async def stream(turn: LiveTurn, after_seq: int, heartbeat_s: float) -> AsyncIterator[str]:
    turn.readers += 1
    # A client claiming more events than the log has would wait for events that never come: start from the top.
    seq = after_seq if after_seq <= len(turn.events) else 0
    try:
        yield "retry: 3000\n\n"
        while True:
            for event in turn.after(seq):
                yield format_event(turn.turn_id, event)
                seq = event.seq
            if turn.terminal and seq >= len(turn.events):
                return
            if not await turn.wait_after(seq, heartbeat_s):
                yield ": ping\n\n"
    finally:
        turn.readers -= 1
        if turn.request.cancel_on_disconnect and turn.readers == 0 and not turn.terminal:
            cancel_turn(turn, "client_disconnected")
