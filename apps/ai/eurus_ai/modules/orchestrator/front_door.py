"""The one front door every surface uses to start a turn (decision 0020).

    turn = await start_turn(caller, request)      # admitted and started (or queued); read turn's events
    result = await run_turn(caller, request)      # the same, then waits for the end: for callers without a stream

In order, before anything runs:
  1. the surface must be built (a surface whose step is not built yet is refused with 403 EUR-CHAT-4031);
  2. the process must not be shutting down (503);
  3. the question is cleaned and checked (400 EUR-CHAT-4001 / 4002);
  4. a retry with the same idempotency key joins the turn already running instead of starting a second one;
  5. the policy is resolved by code from the surface and the caller's roles (policy.py);
  6. the registry applies the limits and the busy rule (503, 429, 409, or a place in the session's queue).
Then the turn's task runs the runner under the hard timeout and makes sure the log ends with exactly one terminal
event, whatever happens: an answer, a Stop, a timeout, a crash. The counts are given back in a `finally`.
"""

import asyncio
import logging
import time
from dataclasses import replace

from eurus_ai.chassis.errors import Problem, unavailable
from eurus_ai.chassis.ids import uuid7

from . import errors, runtime
from .live import LiveTurn
from .policy import resolve_policy
from .surfaces import spec_of
from .turns import Caller, TurnRequest, TurnResult, clean_question

log = logging.getLogger("eurus_ai.orchestrator")


def attach(rt: "runtime.Runtime") -> None:
    """Lets the registry start a queued turn when its session frees up."""
    rt.registry.on_dequeue = lambda turn: _launch(rt, turn)


async def start_turn(caller: Caller, request: TurnRequest) -> LiveTurn:
    rt = runtime.current()
    spec = spec_of(request.surface)
    if not spec.available:
        raise errors.surface_refused(f"Questions from {request.surface} arrive with step {spec.step}")
    if rt.chassis is not None and rt.chassis.lifecycle.draining:
        raise unavailable("This server is shutting down; try again shortly", 2)
    text = clean_question(request.text)
    if request.idempotency_key:
        existing = rt.registry.by_idempotency_key(caller.tenant.org_key, caller.user_id, request.idempotency_key)
        if existing is not None:
            same = (existing.request.text, existing.request.surface, existing.request.conversation_id) == (
                text,
                request.surface,
                request.conversation_id,
            )
            if not same:
                raise Problem(422, "EUR-API-0422", "This Idempotency-Key was already used for a different question")
            return existing
    policy = resolve_policy(
        request.surface, caller.roles, request.delivery, hard_timeout_s=rt.settings.turn_hard_timeout_s
    )
    turn = LiveTurn(uuid7(), caller, replace(request, text=text), policy)
    if rt.registry.admit(turn):
        _launch(rt, turn)
    return turn


async def run_turn(caller: Caller, request: TurnRequest) -> TurnResult:
    """For callers that want the result, not a stream (evaluation, an API client asking for JSON, later workflows)."""
    turn = await start_turn(caller, request)
    await turn.wait_done()
    return turn.result()


def cancel_turn(turn: LiveTurn, reason: str) -> str:
    """Stop. Returns what the caller sees: "cancelling" while the task winds down, or the end it already had."""
    if turn.terminal:
        return turn.result().status
    turn.cancel_reason = turn.cancel_reason or reason
    rt = runtime.current()
    if turn.state == "queued" and rt.registry.withdraw(turn):
        turn.complete(answer_status="cancelled", finish_reason="cancelled")
        rt.registry.release(turn)
        return "cancelled"
    if turn.task is not None:
        turn.task.cancel()
    return "cancelling"


def status_of(turn: LiveTurn) -> str:
    if not turn.terminal:
        return "queued" if turn.state == "queued" else "running"
    return turn.result().status


def _launch(rt: "runtime.Runtime", turn: LiveTurn) -> None:
    # The registry keeps the turn, and the turn keeps its task: a task nobody references can be collected mid-run.
    turn.task = asyncio.create_task(_drive(rt, turn), name=f"turn:{turn.turn_id}")
    turn.task.add_done_callback(lambda _task: _ensure_ended(rt, turn))


def _ensure_ended(rt: "runtime.Runtime", turn: LiveTurn) -> None:
    """A task cancelled before its first step never enters `_drive`, so its `finally` never runs. Without this, such a
    turn would have no terminal event, its waiters would hang, and its slots and session would stay taken."""
    if not turn.terminal:
        if turn.cancel_reason is not None:
            turn.complete(answer_status="cancelled", finish_reason="cancelled")
        else:
            turn.fail(errors.unexpected())
    rt.registry.release(turn)  # does nothing when `_drive` already released it


async def shutdown(timeout_s: float) -> None:
    """The process is stopping: refuse new turns, end the queued ones, stop the running ones and wait for them (at
    most `timeout_s`), so every log ends before the database closes."""
    rt = runtime.current()
    if rt.chassis is not None:
        rt.chassis.lifecycle.start_draining()
    rt.registry.closing = True
    rt.registry.fail_all_queued(unavailable("This server is shutting down; try again shortly", 2))
    tasks = [t.task for t in rt.registry.live_turns() if t.task is not None]
    for turn in rt.registry.live_turns():
        cancel_turn(turn, "shutdown")
    if tasks:
        await asyncio.wait(tasks, timeout=timeout_s)


async def _drive(rt: "runtime.Runtime", turn: LiveTurn) -> None:
    started = time.monotonic()
    deadline = asyncio.timeout(turn.policy.hard_timeout_s)
    try:
        async with deadline:
            await rt.runner.run(turn)
    except TimeoutError as err:
        if not turn.terminal:
            # Only the turn's own deadline is a hard timeout; a timeout from inside the runner is a failure of its own.
            turn.fail(errors.hard_timeout() if deadline.expired() else errors.unexpected())
        if not deadline.expired():
            log.error(
                "turn failed unexpectedly: %s",
                type(err).__name__,
                extra={"fields": {"turn_id": turn.turn_id, "surface": str(turn.policy.surface)}},
            )
    except asyncio.CancelledError:
        if turn.cancel_reason is None:
            raise  # not a Stop: the process is stopping. The `finally` still ends the log.
        task = asyncio.current_task()
        if task is not None:
            task.uncancel()
        if not turn.terminal:
            turn.complete(answer_status="cancelled", finish_reason="cancelled")
    except Problem as p:
        if not turn.terminal:
            turn.fail(p)
    except Exception as err:  # noqa: BLE001 - a bug in the runner must still end the turn, and is logged
        log.error(
            "turn failed unexpectedly: %s",
            type(err).__name__,
            extra={"fields": {"turn_id": turn.turn_id, "surface": str(turn.policy.surface)}},
        )
        if not turn.terminal:
            turn.fail(errors.unexpected())
    finally:
        if not turn.terminal:
            # The runner returned without ending the turn, or the process is stopping: never leave a log open.
            turn.fail(errors.unexpected())
        rt.registry.release(turn)
        result = turn.result()
        log.info(
            "turn ended",
            extra={
                "fields": {
                    "turn_id": turn.turn_id,
                    "surface": str(turn.policy.surface),
                    "delivery": turn.policy.delivery,
                    "outcome": result.status,
                    "error_code": (result.problem or {}).get("code"),
                    "duration_ms": int((time.monotonic() - started) * 1000),
                }
            },
        )
