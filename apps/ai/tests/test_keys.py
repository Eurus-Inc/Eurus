"""The resilient key cache (decision 0011 numbers): a provider outage never turns into "your token is bad"."""

import asyncio

import pytest

from eurus_ai.chassis.keys import (
    BACKOFF_S,
    COOLDOWN_S,
    MAX_STALE_S,
    REFRESH_S,
    KeysUnavailableError,
    NoMatchingKeyError,
    ResilientKeySet,
)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class Provider:
    """A fake key-list endpoint that can go down, and counts how often it was asked."""

    def __init__(self, jwk: dict) -> None:
        self.keys = [jwk]
        self.down = False
        self.calls = 0

    async def __call__(self, url: str) -> dict:
        self.calls += 1
        await asyncio.sleep(0)
        if self.down:
            raise ConnectionError("provider down")
        return {"keys": list(self.keys)}


@pytest.fixture
def setup(signer):
    clock = Clock()
    provider = Provider(signer.public_jwk)
    return clock, provider, ResilientKeySet("http://idp/jwks", provider, clock)


async def test_keys_are_fetched_once_and_reused_until_the_refresh_time(setup):
    clock, provider, keys = setup
    assert await keys.get_key("test-key", "ES256") is not None
    await keys.get_key("test-key", "ES256")
    assert provider.calls == 1
    clock.t += REFRESH_S
    await keys.get_key("test-key", "ES256")
    assert provider.calls == 2


async def test_during_an_outage_the_last_good_keys_work_for_an_hour_then_503(setup):
    clock, provider, keys = setup
    await keys.get_key("test-key", "ES256")
    provider.down = True
    clock.t += REFRESH_S + 1
    assert await keys.get_key("test-key", "ES256") is not None, "stale keys still work"
    calls = provider.calls
    clock.t += 1
    await keys.get_key("test-key", "ES256")
    assert provider.calls == calls, f"no new fetch within {BACKOFF_S} s of a failure"
    clock.t += MAX_STALE_S
    with pytest.raises(KeysUnavailableError):
        await keys.get_key("test-key", "ES256")


async def test_nothing_cached_and_provider_down_is_unavailable_not_a_bad_token(setup):
    _, provider, keys = setup
    provider.down = True
    with pytest.raises(KeysUnavailableError):
        await keys.get_key("test-key", "ES256")


async def test_an_unknown_key_id_forces_one_refresh_at_most_every_30_seconds(setup, signer):
    clock, provider, keys = setup
    await keys.get_key("test-key", "ES256")
    rotated = {**signer.public_jwk, "kid": "rotated"}
    provider.keys.append(rotated)
    assert await keys.get_key("rotated", "ES256") is not None, "a rotation is picked up at once"
    clock.t += COOLDOWN_S  # the rotation above used up this window's one early refresh
    calls = provider.calls
    with pytest.raises(NoMatchingKeyError):
        await keys.get_key("junk-1", "ES256")
    with pytest.raises(NoMatchingKeyError):
        await keys.get_key("junk-2", "ES256")
    assert provider.calls == calls + 1, "junk tokens cannot make us hammer the provider"
    clock.t += COOLDOWN_S
    with pytest.raises(NoMatchingKeyError):
        await keys.get_key("junk-3", "ES256")
    assert provider.calls == calls + 2


async def test_many_waiting_requests_share_one_fetch(setup):
    _, provider, keys = setup
    await asyncio.gather(*(keys.get_key("test-key", "ES256") for _ in range(20)))
    assert provider.calls == 1


async def test_a_key_of_the_wrong_type_never_matches(setup):
    _, _, keys = setup
    with pytest.raises(NoMatchingKeyError):
        await keys.get_key("test-key", "RS256")
