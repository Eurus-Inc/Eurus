"""Tenant context: which organisation ("tenant") a piece of work acts for.

A TenantContext is created in exactly two places:
  - by the auth layer, from the validated token claim ``eurus.tid`` (requests);
  - by ``TenantContext.for_job``, from an event or a platform row our own code wrote (workers, decision 0012).
Never from a header, query or body value. Database helpers take a TenantContext, never a raw org key string, so a tenant
cannot be "typed in" by accident.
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


def is_valid_org_key(value: object) -> bool:
    """The org key becomes part of SQL (a schema name), so only 3-32 lowercase letters and digits are allowed."""
    return isinstance(value, str) and _ORG_KEY.fullmatch(value) is not None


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
    def for_job(cls, org_key: str, org_id: str, job: str) -> "TenantContext":
        """The Python twin of the control plane's ``tenantContextForJob`` (decision 0012).

        For background work on ONE tenant. The user id names the job, so its writes can be traced, and it has no roles,
        so it can never pass a permission check meant for people. Never call it from request-handling code.
        """
        return cls(org_key=org_key, org_id=org_id, user_id=f"system:{job}", roles=())

    @property
    def postgres_schema(self) -> str:
        return f"t_{self.org_key}"

    @property
    def object_prefix(self) -> str:
        return f"t-{self.org_key}"

    @property
    def redis_prefix(self) -> str:
        return f"eurus:{self.org_key}:"
