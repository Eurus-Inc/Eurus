"""The message delivery: an ended turn's answer, split and sent as messages through the delivery ledger (decision 0020).

    answer -> split_message (chunking.py) -> one ledger row per part (pending) -> for each part, in order:
        attempting -> adapter.send -> delivered, or failed and retried after a back-off, or abandoned

Rules:
  - Parts go out in order, and a part is only sent once the one before it was delivered: a customer never gets part 3
    before part 2. A part that is given up stops the rest of that reply.
  - A retry after an UNCERTAIN failure (a lost connection, an error we cannot classify) may duplicate a message the
    platform already took, so it carries a short note saying so. A retry after a clear refusal (rate limit) does not.
  - A refusal that can never succeed (too long, bad format, the person blocked us, the chat is gone) is not retried.
  - The waits are short and few (EURUS_ORCHESTRATOR_DELIVERY_*): a reply that cannot get through in a few minutes is
    left to the recovery at the next start, and abandoned after a day.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from eurus_ai.chassis.tenant import TenantContext

from ..settings import OrchestratorSettings
from . import ledger
from .base import ChannelAdapter, ChannelBinding, SendResult
from .chunking import split_message

log = logging.getLogger("eurus_ai.orchestrator")

DUPLICATE_NOTE = "(Sent again: an earlier copy of this message may already have arrived.)\n\n"
UNCERTAIN_KINDS = frozenset({"transient", "unknown"})


def _backoff_s(settings: OrchestratorSettings, attempt: int, result: SendResult) -> float:
    """The wait after failed attempt `attempt`: the platform's own request if it made one, else 30 s, 120 s, ..."""
    if result.retry_after_s is not None:
        return max(0.0, result.retry_after_s)
    return settings.delivery_retry_base_s * (4 ** (attempt - 1))


def _with_note(content: str, adapter: ChannelAdapter) -> str:
    """The part with the duplicate note, unless the note would make it too long: then the part alone (a missing note
    is better than a refused message)."""
    noted = DUPLICATE_NOTE + content
    return noted if adapter.measure(noted) <= adapter.max_message_length else content


async def send_once(adapter: ChannelAdapter, chat_id: str, content: str, reply_to: str | None) -> SendResult:
    try:
        return await adapter.send(chat_id, content, reply_to)
    except Exception as err:  # noqa: BLE001 - an adapter that raises is an uncertain failure, never a crash of the reply
        log.warning("channel send raised %s", type(err).__name__, extra={"fields": {"channel": adapter.channel}})
        return SendResult(False, error_kind="unknown")


async def send_part(
    db,
    ctx: TenantContext,
    adapter: ChannelAdapter,
    part: ledger.Part,
    settings: OrchestratorSettings,
    *,
    note: bool = False,
) -> bool:
    """Sends one part until it is delivered or given up. True when delivered."""
    while True:
        attempts = await ledger.mark_attempting(db, ctx, part.delivery_id)
        content = _with_note(part.content, adapter) if note else part.content
        # Only the first part answers the person's message; the rest follow it.
        result = await send_once(adapter, part.chat_id, content, part.reply_to if part.part_index == 1 else None)
        if result.success:
            await ledger.mark_delivered(db, ctx, part.delivery_id, result.message_id)
            return True
        kind = result.error_kind or "unknown"
        give_up = result.final or attempts >= settings.delivery_max_attempts
        wait = _backoff_s(settings, attempts, result)
        await ledger.mark_failed(
            db,
            ctx,
            part.delivery_id,
            kind,
            give_up=give_up,
            retry_not_before=None if give_up else datetime.now(UTC) + timedelta(seconds=wait),
        )
        if give_up:
            log.warning(
                "reply part abandoned after %s attempts (%s)",
                attempts,
                kind,
                extra={"fields": {"channel": adapter.channel, "turn_id": part.turn_id}},
            )
            return False
        note = note or kind in UNCERTAIN_KINDS
        await asyncio.sleep(wait)


async def deliver_reply(
    db,
    ctx: TenantContext,
    adapter: ChannelAdapter,
    binding: ChannelBinding,
    settings: OrchestratorSettings,
    *,
    turn_id: str,
    chat_id: str,
    reply_to: str | None,
    text: str,
) -> bool:
    """Splits `text` for the channel, records every part, then sends them in order. True when all were delivered."""
    parts = split_message(text, adapter.max_message_length, adapter.measure)
    rows = await ledger.record(
        db, ctx, turn_id=turn_id, binding=binding, chat_id=chat_id, reply_to=reply_to, parts=parts
    )
    for row in rows:
        if not await send_part(db, ctx, adapter, row, settings):
            return False
    return True


async def recover(db, adapter: ChannelAdapter, binding: ChannelBinding, settings: OrchestratorSettings) -> int:
    """After a restart, BEFORE the account receives anything: sends what it still owes, oldest first. A part that was
    in flight, or that failed uncertainly, is sent with the duplicate note. Returns how many parts were delivered.
    Never run it while replies of this account are being sent, or an in-flight part would be sent twice."""
    ctx = binding.tenant
    delivered = 0
    blocked: set[str] = set()  # turns with an undeliverable part: their later parts stay unsent, in order
    for part in await ledger.open_parts(db, ctx, binding, stale_after_s=settings.delivery_stale_after_s):
        if part.turn_id in blocked:
            continue
        if not part.due:  # still waiting out a back-off: neither it nor its later parts go now
            blocked.add(part.turn_id)
            continue
        uncertain = part.status == "attempting" or (part.status == "failed" and part.last_error in UNCERTAIN_KINDS)
        if await send_part(db, ctx, adapter, part, settings, note=uncertain):
            delivered += 1
        else:
            blocked.add(part.turn_id)
    return delivered
