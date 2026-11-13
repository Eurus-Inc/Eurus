import os
import time
import uuid

# Fixed namespace for deterministic ids (chunks, etc.), so re-processing upserts the same rows.
NAMESPACE = uuid.UUID("6f1c2a52-7d0e-5b0a-9a34-2f4b0e6d9c11")


def uuid7() -> uuid.UUID:
    """UUIDv7: 48-bit millisecond timestamp, then random bits. Sortable by creation time."""
    b = bytearray(os.urandom(16))
    b[0:6] = int(time.time() * 1000).to_bytes(6, "big")
    b[6] = (b[6] & 0x0F) | 0x70
    b[8] = (b[8] & 0x3F) | 0x80
    return uuid.UUID(bytes=bytes(b))


def deterministic_id(*parts: object) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, ":".join(str(p) for p in parts))
