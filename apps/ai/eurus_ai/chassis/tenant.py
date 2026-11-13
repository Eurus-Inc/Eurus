"""Tenant context.

A TenantContext is created only by the auth layer from the validated token claim
``eurus.tid``, never from a header, query or body value. Repositories take a
TenantContext, never a raw orgKey string.
"""

import re
from dataclasses import dataclass

ROLES = (
    "PlatformAdmin",
    "OrgAdmin",
    "Admin",
    "DatasetAdmin",
    "User",
    "ExternalUser",
    "Builder",
    "LiveAgent",
    "Auditor",
)

_ORG_KEY = re.compile(r"[a-z0-9]{3,32}")


def is_valid_org_key(value: str) -> bool:
    return _ORG_KEY.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class TenantContext:
    org_key: str
    org_id: str
    user_id: str
    roles: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not is_valid_org_key(self.org_key):
            raise ValueError(f"invalid orgKey: {self.org_key!r}")

    @classmethod
    def system(cls, org_key: str, actor: str) -> "TenantContext":
        """Context for background work that acts for a tenant without a user (the org id is not needed there)."""
        return cls(org_key=org_key, org_id="", user_id=f"system:{actor}", roles=())

    @property
    def postgres_schema(self) -> str:
        return f"t_{self.org_key}"

    @property
    def object_prefix(self) -> str:
        return f"t-{self.org_key}"

    @property
    def redis_prefix(self) -> str:
        return f"eurus:{self.org_key}:"
