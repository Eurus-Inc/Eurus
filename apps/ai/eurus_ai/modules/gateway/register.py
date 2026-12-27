"""The model register of step 6: which deployments exist and which serve each class (the part of MBD §12.7 needed now).

Built once at start-up and reviewed like code. With the test switch on there is one provider, `local`, with a chat and
an embedding deployment; every chat class and both embedding classes route to them. `vision`, `rerank.default` and `ocr`
have no route, which exercises the "nothing eligible" path (EUR-LLM-0001). With the switch off (step 6 in production),
no class has a route and every call fails visibly with EUR-LLM-0001, instead of silently answering with a fake.

Step 11 loads the same types from versioned configuration (platform catalogue, deployments, prices) and tenant tables
(tenant routes, BYOK) instead (decision D-6j). Callers do not change.
"""

from dataclasses import dataclass

from .adapters.base import ProviderAdapter
from .adapters.local import CHAT_PROFILE, LocalAdapter, embed_profile
from .config import GatewaySettings
from .types import CHAT_CLASSES, EMBED_CLASSES, Deployment, ModelClass


@dataclass(frozen=True, slots=True)
class Route:
    route_id: str
    model_class: ModelClass
    deployment_ids: tuple[str, ...]


class Register:
    def __init__(
        self, deployments: list[Deployment], routes: list[Route], adapters: dict[str, ProviderAdapter]
    ) -> None:
        self.deployments = {d.deployment_id: d for d in deployments}
        self.routes = {r.model_class: r for r in routes}
        self.adapters = adapters
        # Checked once here, so a call can never fail on a broken register (a missing deployment or adapter, or an
        # embedding deployment that does not say which vector space it produces).
        for d in deployments:
            if d.adapter_id not in adapters:
                raise ValueError(f"deployment {d.deployment_id} uses unknown adapter {d.adapter_id}")
            if d.profile.mode == "embedding" and not d.profile.vector_space_id:
                raise ValueError(f"embedding deployment {d.deployment_id} has no vector space id")
        for r in routes:
            missing = [i for i in r.deployment_ids if i not in self.deployments]
            if missing:
                raise ValueError(f"route {r.route_id} names unknown deployments {missing}")

    def adapter(self, dep: Deployment) -> ProviderAdapter:
        return self.adapters[dep.adapter_id]

    def describe(self) -> dict:
        """For the readiness details: which class goes where, so a missing route is visible at once."""
        return {c.value: list(r.deployment_ids) for c, r in sorted(self.routes.items())}


def build_register(settings: GatewaySettings) -> Register:
    if not settings.test_adapters:
        return Register([], [], {})
    local = LocalAdapter(settings.local_dims, settings.local_chunk_words, settings.local_delay_ms)
    chat = Deployment("local-chat", "eurus", "local", "local-extractive", "local", "local", CHAT_PROFILE)
    embed = Deployment(
        "local-embed", "eurus", "local", "local-hash-bow", "local", "local", embed_profile(settings.local_dims)
    )
    routes = [Route(f"platform-{c.value}", c, ("local-chat",)) for c in sorted(CHAT_CLASSES - {ModelClass.VISION})]
    routes += [Route(f"platform-{c.value}", c, ("local-embed",)) for c in sorted(EMBED_CLASSES)]
    if settings.classes is not None:
        routes = [r for r in routes if r.model_class in settings.classes]
    return Register([chat, embed], routes, {"local": local})
