"""Every way a question can reach the orchestrator (a "surface"), and what each one may do (decision 0020).

All surfaces feed ONE turn engine (front_door.py). A surface only decides how a question arrives and how the reply
leaves; the engine, the prompt and the safety rules are the same everywhere. What differs per surface is fixed here,
in code, and never chosen by the caller or the model:

  - who is on the other side (staff, a customer, or nobody: a system);
  - whether a person is watching (attended). Unattended work gets the strictest defaults, because nobody is there to
    correct or approve it;
  - how the reply leaves: streamed (SSE), as whole messages (a messaging channel), or as a result object (a caller
    that waits for the end);
  - what happens when a second message arrives while a turn is still running in the same session: refuse it (409),
    queue it behind the running one, or nothing (a surface without sessions);
  - whether the surface can be used yet. A surface whose step is not built is listed here, but refused.

Where the surface comes from: for HTTP routes, the token's `eurus.ctx` claim (chassis AuthContext.channel), never the
request body; for messaging, the channel binding the adapter was registered with; for in-process callers (evaluation,
later workflows), the caller's code.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

Audience = Literal["staff", "customer", "system"]
Delivery = Literal["stream", "message", "result"]
BusyMode = Literal["reject", "queue", "none"]


class Surface(StrEnum):
    WEB = "web"  # the web app's chat screen (steps 9, 17)
    API = "api"  # programmatic callers with a token (the default channel of a token without `eurus.ctx`)
    PLAYGROUND = "playground"  # an assistant's test panel (step 13)
    EXTERNAL = "external"  # the page for an organization's signed-in customers and partners (step 17)
    WIDGET = "widget"  # the embeddable website assistant (step 24)
    TEAMS = "teams"  # Microsoft Teams (step 25)
    MESSAGING = "messaging"  # WhatsApp, customer email, SMS through a channel adapter (step 30)
    DESK_HELPER = "desk_helper"  # suggestions for a person in the live-agent desk (steps 23, 37)
    WORKFLOW = "workflow"  # an agent step inside a workflow run (steps 26, 27)
    SCHEDULE = "schedule"  # a scheduled job or monitor (steps 26, 27)
    EVAL = "eval"  # the evaluation runner (step 16)


@dataclass(frozen=True, slots=True)
class SurfaceSpec:
    surface: Surface
    audience: Audience
    attended: bool
    deliveries: tuple[Delivery, ...]  # the first is the default
    busy: BusyMode
    available: bool  # False: listed for the plan, refused until its step is built
    step: str  # where it is built, for the refusal text and the docs


SPECS: dict[Surface, SurfaceSpec] = {
    s.surface: s
    for s in (
        SurfaceSpec(Surface.WEB, "staff", True, ("stream",), "reject", True, "9"),
        SurfaceSpec(Surface.API, "staff", False, ("stream", "result"), "reject", True, "9"),
        SurfaceSpec(Surface.PLAYGROUND, "staff", True, ("stream",), "reject", False, "13"),
        SurfaceSpec(Surface.EXTERNAL, "customer", True, ("stream",), "reject", False, "17"),
        SurfaceSpec(Surface.WIDGET, "customer", True, ("stream",), "reject", False, "24"),
        SurfaceSpec(Surface.TEAMS, "staff", True, ("message",), "queue", False, "25"),
        # Available as scaffolding: the adapter interface, splitting and the delivery ledger exist, and an in-memory
        # loopback adapter drives them. Real channels arrive with step 30.
        SurfaceSpec(Surface.MESSAGING, "customer", True, ("message",), "queue", True, "30"),
        SurfaceSpec(Surface.DESK_HELPER, "staff", True, ("result",), "reject", False, "23"),
        SurfaceSpec(Surface.WORKFLOW, "system", False, ("result",), "none", False, "26"),
        SurfaceSpec(Surface.SCHEDULE, "system", False, ("result",), "none", False, "26"),
        SurfaceSpec(Surface.EVAL, "system", False, ("result",), "none", True, "16"),
    )
}

# Token channels (`eurus.ctx`) that may start a turn through the HTTP chat route. Every other channel, and every
# unknown value, is refused there: a token minted for Teams cannot pose as the web app.
HTTP_SURFACES: frozenset[Surface] = frozenset(
    {Surface.WEB, Surface.API, Surface.PLAYGROUND, Surface.EXTERNAL, Surface.WIDGET}
)


def spec_of(surface: Surface) -> SurfaceSpec:
    return SPECS[surface]


def http_surface(token_channel: str) -> Surface | None:
    """The surface of an HTTP turn, from the token's channel claim alone. None for a channel the chat route does not
    serve (the caller gets 403)."""
    try:
        surface = Surface(token_channel)
    except ValueError:
        return None
    return surface if surface in HTTP_SURFACES else None
