"""The turn policy: what one turn may do, chosen by code from the surface and the caller (decision 0020).

One engine runs every surface; the policy is what makes customer chat, staff questions and unattended runs behave
differently. It is resolved once, before the turn starts, from facts the caller cannot forge (the surface from the token
or the channel binding, the roles from the token), and the turn only reads it. The model never sees or changes it.

Step 9 has one kind of answer (grounded, no tools), so most fields hold the same value for every surface today. They
exist now so later steps fill them in one place instead of adding checks around the engine:
  - general_knowledge: may the answer use the model's own knowledge? Never for a customer, whatever an admin sets
    later (product rule: customer chat answers only from approved content). Off for everyone until assistants carry
    the switch (step 13).
  - tools: the actions the turn may call. None until the actions catalogue exists (steps 26-28).
  - persist: is the turn written to a conversation? Evaluation runs are not.
"""

from dataclasses import dataclass

from .surfaces import Audience, BusyMode, Delivery, Surface, spec_of

# Roles that make the caller a customer whatever the surface: an organization's own customers and partners.
CUSTOMER_ROLES = frozenset({"ExternalUser"})


@dataclass(frozen=True, slots=True)
class TurnPolicy:
    surface: Surface
    audience: Audience
    attended: bool
    delivery: Delivery
    busy: BusyMode
    general_knowledge: bool
    tools: tuple[str, ...]
    persist: bool
    retrieval_origin: str  # what retrieval records as the search's origin: "chat" or "eval"
    hard_timeout_s: float


def resolve_policy(
    surface: Surface, roles: tuple[str, ...], delivery: Delivery | None, *, hard_timeout_s: float
) -> TurnPolicy:
    """The policy for one turn. `delivery` None takes the surface's default; a delivery the surface does not offer is
    a programming error of the entry point (the HTTP route checks `Accept` against the surface first)."""
    spec = spec_of(surface)
    chosen = delivery or spec.deliveries[0]
    if chosen not in spec.deliveries:
        raise ValueError(f"surface {surface} does not deliver by {chosen}")
    audience: Audience = "customer" if CUSTOMER_ROLES.intersection(roles) else spec.audience
    return TurnPolicy(
        surface=surface,
        audience=audience,
        attended=spec.attended,
        delivery=chosen,
        busy=spec.busy,
        # A customer never gets general knowledge. Staff will be able to, once an assistant allows it (step 13).
        general_knowledge=False,
        tools=(),
        persist=surface is not Surface.EVAL,
        retrieval_origin="eval" if surface is Surface.EVAL else "chat",
        hard_timeout_s=hard_timeout_s,
    )
