"""The shape every messaging channel adapter has (WhatsApp, customer email, SMS; later Teams), decision 0020.

Channel quirks stay inside the adapter: how it connects, how long a message may be, how its platform reports a failed
send. The engine sees one kind of turn. An adapter has three duties and nothing else:

    connect()      start receiving (a webhook route, a socket, a poll); True when it works
    disconnect()   stop
    send(...)      post one message to one chat and say exactly what happened (SendResult)

Inbound messages reach the engine through ChannelHub.receive (hub.py), never directly: the hub first decides which
organization the message belongs to, from the binding the adapter was registered with, and drops a message it cannot
place. Real adapters arrive with step 30; LoopbackAdapter (loopback.py) is the in-memory one used by tests and dev.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from eurus_ai.chassis.tenant import TenantContext

# Why a send failed, in words the delivery ledger can act on without reading platform error text:
#   too_long     the platform refused the size: never retried as is
#   bad_format   the markup was refused: never retried as is
#   forbidden    the chat cannot be reached any more (blocked, opted out): never retried
#   not_found    the chat or thread is gone: never retried
#   rate_limited the platform asked us to slow down: retried after retry_after
#   transient    a connection problem: retried
#   unknown      anything else: retried, because silence is worse than a possible duplicate
SendErrorKind = Literal["too_long", "bad_format", "forbidden", "not_found", "rate_limited", "transient", "unknown"]
FINAL_ERROR_KINDS: frozenset[str] = frozenset({"too_long", "bad_format", "forbidden", "not_found"})


@dataclass(frozen=True, slots=True)
class SendResult:
    success: bool
    message_id: str | None = None  # the platform's id of the sent message
    error_kind: SendErrorKind | None = None  # set when success is False
    retry_after_s: float | None = None  # the platform's own requested wait, which beats our back-off

    @property
    def final(self) -> bool:
        """True when sending the same text again can never succeed."""
        return not self.success and self.error_kind in FINAL_ERROR_KINDS


@dataclass(frozen=True, slots=True)
class InboundMessage:
    """One message from a person on a channel, as the adapter received it. Its text is the person's question; nothing
    in it can choose the organization, the assistant or the policy."""

    chat_id: str  # the platform's conversation (a phone number thread, an email thread, a chat)
    sender_id: str  # the platform's id of the person (a phone number, an address): personal data, never logged
    text: str
    message_id: str | None = None
    thread_id: str | None = None
    chat_type: Literal["direct", "group"] = "direct"
    received_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True, slots=True)
class ChannelBinding:
    """Which organization a channel account serves. Made by our own code from the organization's channel settings
    (step 30: the connector hub), never from an incoming message. `tenant` is a job context
    (TenantContext.for_job): it has no roles, so it can never pass a permission check meant for people."""

    channel: str  # "whatsapp", "email", "sms", "loopback"
    account_id: str  # the organization's number, address or bot id on that channel
    tenant: TenantContext


class ChannelAdapter(ABC):
    channel: str = "unknown"
    max_message_length: int = 4096
    # How the platform measures length (code points by default; some count UTF-16 units).
    measure: Callable[[str], int] = staticmethod(len)

    @abstractmethod
    async def connect(self) -> bool: ...

    @abstractmethod
    async def disconnect(self) -> None: ...

    @abstractmethod
    async def send(self, chat_id: str, content: str, reply_to: str | None = None) -> SendResult: ...
