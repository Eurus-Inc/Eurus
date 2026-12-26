"""Identifiers for new records: UUIDv7, the same format the control plane makes (chassis/ids.ts).

The first 48 bits are the creation time in milliseconds and the rest is random, so ids made later sort after ids made
earlier. That keeps database indexes compact and makes "newest first" cheap. Python 3.12 has no uuid7 of its own.
"""

import os
import re
import time

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def uuid7(now_ms: int | None = None) -> str:
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    b = bytearray(ms.to_bytes(6, "big") + os.urandom(10))
    b[6] = (b[6] & 0x0F) | 0x70  # version 7
    b[8] = (b[8] & 0x3F) | 0x80  # the RFC 4122 variant
    h = b.hex()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def is_uuid(value: object) -> bool:
    """True if the value is text in UUID form (any version 1-8), as the control plane checks it."""
    return isinstance(value, str) and _UUID.fullmatch(value) is not None
