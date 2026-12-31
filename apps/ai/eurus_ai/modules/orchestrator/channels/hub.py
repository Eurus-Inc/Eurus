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
from . import delivery
from .base import ChannelAdapter, ChannelBinding, InboundMessage

log = logging.getLogger("eurus_ai.orchestrator")

Outcome = Literal["started", "queued", "dropped", "refused"]

# Fixed texts a person on a channel can get from the hub itself (the answer's own texts come from the runner).
TEXT_FAILED = "Sorry, I can't answer that right now. Please try again later."
TEXT_WAIT = "I'm still answering your earlier messages. Please wait for my reply."
TEXT_BUSY = "I can't take new questions right now. Please try again in a few minutes."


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
        """Connects every adapter, then delivers what each account still owes. Returns the parts delivered."""
        delivered = 0
        db = runtime.current().chassis.db
        for route in self._routes.values():
            if not await route.adapter.connect():
                log.warning("channel adapter did not connect", extra={"fields": {"channel": route.binding.channel}})
                continue
            delivered += await delivery.recover(db, route.adapter, route.binding, runtime.current().settings)
        return delivered

    async def stop(self) -> None:
        """Waits for replies being sent (a send in flight stays `attempting` if it is cut off), then disconnects."""
        if self._deliveries:
            await asyncio.gather(*self._deliveries, return_exceptions=True)
        for route in self._routes.values():
            await route.adapter.disconnect()

    async def idle(self) -> None:
        """Waits until every reply started so far has been delivered or given up (for tests and shutdown)."""
        while self._deliveries:
            await asyncio.gather(*list(self._deliveries), return_exceptions=True)

    async def receive(self, channel: str, account_id: str, message: InboundMessage) -> Outcome:
        route = self._routes.get((channel, account_id))
        if route is None:
            log.warning("message for an unregistered channel account dropped", extra={"fields": {"channel": channel}})
            return "dropped"
        binding = route.binding
        caller = Caller(binding.tenant, f"{binding.channel}:{binding.account_id}:{message.sender_id}", ())
        request = TurnRequest(
            surface=Surface.MESSAGING,
            text=message.text,
            session_key=session_key_for(binding, message),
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
        text = TEXT_WAIT if p.code in (errors.SESSION_QUEUE_FULL, errors.USER_LIMIT) else TEXT_BUSY
        log.info("channel message refused: %s", p.code, extra={"fields": {"channel": route.binding.channel}})
        # Not ledgered: a lost notice costs nothing, and retrying it later would only confuse.
        await delivery.send_once(route.adapter, message.chat_id, text, message.message_id)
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
