"""The seam for calls the AI plane makes on its own behalf (decision 0012; step 5 design §10.4).

From step 9 the orchestrator calls the control plane's internal routes (begin a turn, heartbeat, finalize) for a
tenant, without a person's token in hand. It must then prove who it is with a SERVICE token: issued for one tenant,
one audience and a short list of actions, living 300 s (MBD §5.9.1). Never a shared secret with the tenant in the
body, which would let any holder act for any tenant.

Only the interface exists now, so later code has one fixed place to ask; there is no implementation until the first
caller needs one (step 9). Tests can pass a fake.
"""

from typing import Protocol

from eurus_ai.chassis.tenant import TenantContext


class ServiceTokenProvider(Protocol):
    async def token_for(self, ctx: TenantContext, audience: str, actions: tuple[str, ...]) -> str:
        """A bearer token for `ctx`'s tenant only, for `audience` only, allowing only `actions`."""
        ...
