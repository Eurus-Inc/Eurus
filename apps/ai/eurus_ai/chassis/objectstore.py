"""Where uploaded files are read from: the AI plane's twin of the control plane's chassis/objectstore.ts (D-7t).

The control plane stores each uploaded file under a key "t-<orgKey>/<datasetId>/<documentId>". Ingestion reads the same
key. Today both apps keep files in one folder on disk (EURUS_PLATFORM_OBJECT_DIR), which compose mounts into both
containers; a cloud store (S3, MinIO) can replace `LocalDiskObjectStore` later without touching ingestion, because it
only calls the methods of `ObjectStore`.

The AI plane only READS objects. Writing and deleting stay with the control plane, which owns the files.
"""

import os
from pathlib import Path
from typing import Protocol

from eurus_ai.chassis.blocking import Blocking


class ObjectNotFound(Exception):
    """Nothing is stored under the key."""


class ObjectTooLarge(Exception):
    """The object is larger than the caller allows. Raised before the bytes are read into memory."""


class InvalidObjectKey(Exception):
    """The key would point outside the store (for example "../x"), or is not a plain relative key."""


class ObjectStore(Protocol):
    async def get(self, key: str, *, max_bytes: int) -> bytes:
        """The bytes stored under `key`. Raises ObjectNotFound, ObjectTooLarge or InvalidObjectKey."""
        ...

    async def exists(self, key: str) -> bool: ...


class LocalDiskObjectStore:
    """Each object is a file below one root folder (the control plane's LocalDiskObjectStore, read side)."""

    def __init__(self, root: str, blocking: Blocking, read_timeout_s: float = 30.0) -> None:
        self.root = Path(root).resolve()
        self._blocking = blocking
        # Reading a 20 MB file from a local disk takes milliseconds; the limit only stops a hung network disk from
        # holding a worker for ever.
        self._timeout_s = read_timeout_s

    def _path(self, key: str) -> Path:
        # The same rule as the control plane: the resolved path must stay below the root. A key such as "../x" or an
        # absolute path is refused before anything touches the disk.
        if not key or key.startswith("/") or "\\" in key or "\x00" in key:
            raise InvalidObjectKey("invalid object key")
        full = (self.root / key).resolve()
        if self.root not in full.parents:
            raise InvalidObjectKey("invalid object key")
        return full

    def _read(self, path: Path, max_bytes: int) -> bytes:
        try:
            # O_NOFOLLOW: a symbolic link planted in the store must not lead outside it.
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError as err:
            raise ObjectNotFound("no object under this key") from err
        except IsADirectoryError as err:
            raise ObjectNotFound("no object under this key") from err
        with os.fdopen(fd, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            if size > max_bytes:
                raise ObjectTooLarge(f"the object is {size} bytes, more than {max_bytes}")
            # Read one byte more than allowed, so a file that grew after the size check is still caught.
            data = f.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ObjectTooLarge(f"the object is larger than {max_bytes} bytes")
        return data

    async def get(self, key: str, *, max_bytes: int) -> bytes:
        path = self._path(key)
        return await self._blocking.run_io(self._read, path, max_bytes, timeout_s=self._timeout_s)

    async def exists(self, key: str) -> bool:
        path = self._path(key)
        return await self._blocking.run_io(path.is_file, timeout_s=self._timeout_s)
