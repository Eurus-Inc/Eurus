"""Server-Sent Events (MBD §21.11): `id: <stream>:<seq>`, `event`, one-line JSON `data`, `retry` once, `: ping`."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

from eurus_ai.chassis.errors import Problem

log = logging.getLogger("eurus_ai.orchestrator")

HEARTBEAT_SECONDS = 15.0
HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"}


def format_event(stream_id: str, seq: int, event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    return f"id: {stream_id}:{seq}\nevent: {event}\ndata: {payload}\n\n"


async def stream(
    events: AsyncIterator[tuple[str, dict[str, Any]]], stream_id: str, heartbeat: float = HEARTBEAT_SECONDS
) -> AsyncIterator[str]:
    """Writes events as they are produced, with a heartbeat comment while the producer is busy."""
    queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

    async def produce() -> None:
        try:
            async for item in events:
                await queue.put(item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # The stream has begun, so the status line is already sent: the failure travels as a final event.
            log.exception("stream failed after it began")
            code = exc.code if isinstance(exc, Problem) else "EUR-API-0500"
            status = exc.status if isinstance(exc, Problem) else 500
            detail = exc.detail if isinstance(exc, Problem) else "Unexpected error"
            await queue.put(
                (
                    "error",
                    {
                        "type": "about:blank",
                        "title": HTTPStatus(status).phrase,
                        "status": status,
                        "code": code,
                        "detail": detail,
                    },
                )
            )
        finally:
            await queue.put(None)

    task = asyncio.create_task(produce())
    yield "retry: 3000\n\n"
    seq = 0
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=heartbeat)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            if item is None:
                break
            seq += 1
            yield format_event(stream_id, seq, *item)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
