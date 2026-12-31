"""Messaging channels: the adapter shape, splitting long answers, the delivery ledger and the hub (decision 0020).

Scaffolding for step 30: everything a channel needs except a real platform. LoopbackAdapter stands in for one.
"""

from .base import ChannelAdapter, ChannelBinding, InboundMessage, SendResult
from .chunking import split_message
from .hub import ChannelHub, session_key_for
from .loopback import LoopbackAdapter

__all__ = [
    "ChannelAdapter",
    "ChannelBinding",
    "ChannelHub",
    "InboundMessage",
    "LoopbackAdapter",
    "SendResult",
    "session_key_for",
    "split_message",
]
