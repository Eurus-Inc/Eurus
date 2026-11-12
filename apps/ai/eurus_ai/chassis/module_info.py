from typing import Literal

from pydantic import BaseModel


class ModuleInfo(BaseModel):
    """Describes one module (one MBD service) for the readiness report."""

    name: str
    mbd_service: str
    prefixes: list[str]
    spec: str
    status: Literal["skeleton", "in_progress", "done"]
