"""The channel hub: where every messaging channel's messages enter the turn engine (decision 0020).

    hub.register(binding, adapter)                one organization's account on one channel
    await hub.start()                             connect the adapters, then send what was owed before a restart
    await hub.receive(channel, account, message)  one message from a person

`receive` first fixes WHO the message is for, from the registered binding alone. A message for an account nobody
registered is dropped with a warning; it is never given to a default organization. Then:
  - the session is one chat on one account (in a group chat, one person in it), so each conversation keeps its order;
  - the policy is the messaging surface's: a customer, sources only, replies as whole messages, and a message that
    arrives while an answer is still being written waits behind it (surfaces.py, registry.py);
  - when the turn ends, its answer goes out through the delivery ledger (delivery.py).
Refusals the person can do something about get one short reply (wait, try later); the rest are logged.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal

from eurus_ai.chassis.errors import Problem

from .. import errors, runtime
from ..front_door import start_turn
from ..live import LiveTurn
from ..surfaces import Surface
from ..turns import Caller, TurnRequest, TurnResult
from . import delivery, ledger
from .base import ChannelAdapter, ChannelBinding, InboundMessage

log = logging.getLogger("eurus_ai.orchestrator")

Outcome = Literal["started", "queued", "dropped", "refused"]

# Fixed texts a person on a channel can get from the hub itself (the answer's own texts come from the runner).
TEXT_FAILED = "Sorry, I can't answer that right now. Please try again later."
TEXT_WAIT = "I'm still answering your earlier messages. Please wait for my reply."
TEXT_BUSY = "I can't take new questions right now. Please try again in a few minutes."
TEXT_TOO_LONG = "That message is too long for me to answer. Please send a shorter question."
# The ledger's limit on a chat id and a message id; a longer one could never be recorded, so its reply would be lost.
MAX_CHAT_ID_CHARS = 256


@dataclass(frozen=True, slots=True)
class _Route:
    binding: ChannelBinding
    adapter: ChannelAdapter


def session_key_for(binding: ChannelBinding, message: InboundMessage) -> str:
    """One session per chat on one account; in a group, per person, so two people's questions never wait on each
    other. Kept in memory only (it holds the chat id)."""
    parts = [
        binding.tenant.org_key,
        "messaging",
        binding.channel,
        binding.account_id,
        message.chat_type,
        message.chat_id,
    ]
    parts.append(message.thread_id or "-")
    if message.chat_type == "group":
        parts.append(message.sender_id)
    return ":".join(parts)


def reply_text(result: TurnResult) -> str | None:
    """What the person gets for an ended turn: the answer, or the fixed failure text. Nothing for a Stop."""
    if result.status == "cancelled":
        return None
    if result.status == "completed" and result.text.strip():
        return result.text
    return TEXT_FAILED


class ChannelHub:
    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], _Route] = {}
        self._deliveries: set[asyncio.Task] = set()
        # The last reply started per session: the next one waits for it, so replies in one chat leave in the order the
        # questions came, even when a later answer is ready first.
        self._last_in_session: dict[str, asyncio.Task] = {}

    def register(self, binding: ChannelBinding, adapter: ChannelAdapter) -> None:
        if adapter.channel != binding.channel:
            raise ValueError(f"adapter for {adapter.channel} cannot serve a {binding.channel} binding")
        held = self._routes.get((binding.channel, binding.account_id))
        if held is not None and held.binding.tenant.org_key != binding.tenant.org_key:
            # One number or address belongs to one organization. A second binding must never silently take over
            # another organization's customers.
            raise ValueError(f"{binding.channel} account is already bound to another organization")
        self._routes[(binding.channel, binding.account_id)] = _Route(binding, adapter)

    async def start(self) -> int:
        """Connects every adapter, then delivers what each account still owes. Returns the parts delivered.

        The cut-off is read BEFORE the adapter connects: a message that arrives during the recovery gets its own
        delivery task, and the recovery never sends that reply a second time. One account that fails (a broken
        schema, an adapter that raises) is logged and skipped; the others still start."""
        delivered = 0
        rt = runtime.current()
        db = rt.chassis.db
        for route in self._routes.values():
            fields = {"channel": route.binding.channel}
            try:
                cutoff = await ledger.database_now(db, route.binding.tenant)
                if not await route.adapter.connect():
                    log.warning("channel adapter did not connect", extra={"fields": fields})
                    continue
                delivered += await delivery.recover(
                    db, route.adapter, route.binding, rt.settings, created_before=cutoff
                )
            except Exception as err:  # noqa: BLE001 - see the docstring
                log.error("channel account did not start: %s", type(err).__name__, extra={"fields": fields})
        return delivered

    async def stop(self, timeout_s: float = 30.0) -> None:
        """Waits for replies being sent, at most `timeout_s` (a send cut off stays `attempting` and the next start
        sends it again with the duplicate note), then disconnects."""
        if self._deliveries:
            await asyncio.wait(list(self._deliveries), timeout=timeout_s)
        for route in self._routes.values():
            try:
                await route.adapter.disconnect()
            except Exception as err:  # noqa: BLE001 - one adapter must not keep the others connected
                log.warning("channel adapter did not disconnect: %s", type(err).__name__)

    async def idle(self) -> None:
        """Waits until every reply started so far has been delivered or given up (for tests and shutdown)."""
        while self._deliveries:
            await asyncio.gather(*list(self._deliveries), return_exceptions=True)

    async def receive(self, channel: str, account_id: str, message: InboundMessage) -> Outcome:
        route = self._routes.get((channel, account_id))
        if route is None:
            log.warning("message for an unregistered channel account dropped", extra={"fields": {"channel": channel}})
            return "dropped"
        too_long = len(message.chat_id) > MAX_CHAT_ID_CHARS or len(message.message_id or "") > MAX_CHAT_ID_CHARS
        if not message.chat_id or too_long:
            log.warning("message with an unusable chat or message id dropped", extra={"fields": {"channel": channel}})
            return "dropped"
        binding = route.binding
        caller = Caller(binding.tenant, f"{binding.channel}:{binding.account_id}:{message.sender_id}", ())
        # Platforms deliver a message again when they did not see our acknowledgement. The platform's message id is
        # the retry key: a message seen before (while its turn is kept) is not answered twice.
        key = f"msg:{message.message_id}" if message.message_id else None
        rt = runtime.current()
        if key is not None and rt.registry.by_idempotency_key(binding.tenant.org_key, caller.user_id, key) is not None:
            log.info("channel message seen before, not answered again", extra={"fields": {"channel": channel}})
            return "dropped"
        request = TurnRequest(
            surface=Surface.MESSAGING,
            text=message.text,
            session_key=session_key_for(binding, message),
            idempotency_key=key,
            delivery="message",
        )
        try:
            turn = await start_turn(caller, request)
        except Problem as p:
            return await self._refused(route, message, p)
        session = request.session_key
        before = self._last_in_session.get(session)
        task = asyncio.create_task(self._deliver(route, message, turn, before), name=f"delivery:{turn.turn_id}")
        self._deliveries.add(task)
        self._last_in_session[session] = task

        def done(t: asyncio.Task) -> None:
            self._deliveries.discard(t)
            if self._last_in_session.get(session) is t:
                del self._last_in_session[session]

        task.add_done_callback(done)
        return "queued" if turn.state == "queued" else "started"

    async def _refused(self, route: _Route, message: InboundMessage, p: Problem) -> Outcome:
        if p.code in (errors.QUESTION_EMPTY,):
            return "dropped"  # a sticker or an empty message: nothing to answer
        if p.code in (errors.SESSION_QUEUE_FULL, errors.USER_LIMIT):
            text = TEXT_WAIT
        elif p.code == errors.QUESTION_TOO_LONG:
            text = TEXT_TOO_LONG  # sending it again would fail the same way
        else:
            text = TEXT_BUSY
        log.info("channel message refused: %s", p.code, extra={"fields": {"channel": route.binding.channel}})
        # Not ledgered: a lost notice costs nothing, and retrying it later would only confuse.
        timeout_s = runtime.current().settings.delivery_send_timeout_s
        await delivery.send_once(route.adapter, message.chat_id, text, message.message_id, timeout_s=timeout_s)
        return "refused"

    async def _deliver(
        self, route: _Route, message: InboundMessage, turn: LiveTurn, before: asyncio.Task | None
    ) -> None:
        await turn.wait_done()
        if before is not None:
            await asyncio.gather(before, return_exceptions=True)  # the earlier reply in this chat goes first
        text = reply_text(turn.result())
        if text is None:
            return
        rt = runtime.current()
        try:
            await delivery.deliver_reply(
                rt.chassis.db,
                route.binding.tenant,
                route.adapter,
                route.binding,
                rt.settings,
                turn_id=turn.turn_id,
                chat_id=message.chat_id,
                reply_to=message.message_id,
                text=text,
            )
        except Exception as err:  # noqa: BLE001 - the ledger keeps what was recorded; the next start sends it
            log.error(
                "reply delivery failed: %s",
                type(err).__name__,
                extra={"fields": {"channel": route.binding.channel, "turn_id": turn.turn_id}},
            )
