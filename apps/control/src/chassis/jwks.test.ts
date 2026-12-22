// Tests for jwks.ts: keeping the sign-in provider's keys through an outage. A fake fetcher stands in for the provider
// (it can be switched to "down") and a fake clock moves time forward, so hours pass in milliseconds.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { exportJWK, generateKeyPair, JSONWebKeySet, jwtVerify, SignJWT } from 'jose';
import { BACKOFF_MS, COOLDOWN_MS, KeysUnavailableError, MAX_STALE_MS, REFRESH_MS, ResilientKeySet } from './jwks';

async function signer(kid: string) {
  const { publicKey, privateKey } = await generateKeyPair('ES256');
  const jwk = { ...(await exportJWK(publicKey)), kid, alg: 'ES256' };
  const sign = () => new SignJWT({}).setProtectedHeader({ alg: 'ES256', kid }).setIssuedAt().setExpirationTime('5m').sign(privateKey);
  return { jwk, sign };
}

/** A fake provider: serves `keys`, or fails while `down` is true. Counts fetches. */
function provider(keys: JSONWebKeySet['keys']) {
  const state = { keys, down: false, fetches: 0 };
  const fetcher = async () => {
    state.fetches++;
    if (state.down) throw new Error('connect ECONNREFUSED');
    return { keys: state.keys };
  };
  return { state, fetcher };
}

const verify = (set: ResilientKeySet, token: string) => jwtVerify(token, set.getKey);

test('the keys are fetched once and reused until the refresh interval', async () => {
  const a = await signer('a');
  const p = provider([a.jwk]);
  let now = 0;
  const set = new ResilientKeySet('https://idp.example/jwks', p.fetcher, () => now);
  await verify(set, await a.sign());
  await verify(set, await a.sign());
  assert.equal(p.state.fetches, 1);
  now = REFRESH_MS;
  await verify(set, await a.sign());
  assert.equal(p.state.fetches, 2, 'refreshed after the interval');
});

test('when the provider is down, the last good keys keep working for up to an hour, then it is "unavailable"', async () => {
  const a = await signer('a');
  const p = provider([a.jwk]);
  let now = 0;
  const set = new ResilientKeySet('https://idp.example/jwks', p.fetcher, () => now);
  await verify(set, await a.sign());
  p.state.down = true;
  now = REFRESH_MS + 1; // a refresh is due, and fails
  await verify(set, await a.sign()); // still accepted with the old keys
  now = MAX_STALE_MS - 1;
  await verify(set, await a.sign());
  now = MAX_STALE_MS + 1;
  await assert.rejects(verify(set, await a.sign()), KeysUnavailableError, 'too stale: our problem, not the token');
});

test('with no keys at all (provider down from the start) the answer is "unavailable", not "bad token"', async () => {
  const p = provider([]);
  p.state.down = true;
  const set = new ResilientKeySet('https://idp.example/jwks', p.fetcher, () => 0);
  const a = await signer('a');
  await assert.rejects(verify(set, await a.sign()), KeysUnavailableError);
});

test('after a failed fetch, requests do not each retry: there is a back-off', async () => {
  const p = provider([]);
  p.state.down = true;
  let now = 0;
  const set = new ResilientKeySet('https://idp.example/jwks', p.fetcher, () => now);
  const a = await signer('a');
  for (let i = 0; i < 5; i++) await assert.rejects(verify(set, await a.sign()), KeysUnavailableError);
  assert.equal(p.state.fetches, 1, 'one fetch, then back-off');
  now = BACKOFF_MS;
  await assert.rejects(verify(set, await a.sign()), KeysUnavailableError);
  assert.equal(p.state.fetches, 2, 'tries again after the back-off');
});

test('many requests at once share one fetch', async () => {
  const a = await signer('a');
  const p = provider([a.jwk]);
  const set = new ResilientKeySet('https://idp.example/jwks', p.fetcher, () => 0);
  const tokens = await Promise.all(Array.from({ length: 10 }, () => a.sign()));
  await Promise.all(tokens.map((t) => verify(set, t)));
  assert.equal(p.state.fetches, 1);
});

test('a new key id (the provider rotated keys) triggers one early refresh, at most once per cool-down', async () => {
  const a = await signer('a');
  const b = await signer('b');
  const p = provider([a.jwk]);
  let now = 0;
  const set = new ResilientKeySet('https://idp.example/jwks', p.fetcher, () => now);
  await verify(set, await a.sign());
  p.state.keys = [a.jwk, b.jwk]; // rotation at the provider
  now = 1000;
  await verify(set, await b.sign()); // unknown kid -> refresh -> found
  assert.equal(p.state.fetches, 2);
  // A forged token with yet another kid: one more refresh is allowed only after the cool-down.
  const c = await signer('c');
  now = 2000;
  await assert.rejects(verify(set, await c.sign()), (e: { code?: string }) => e.code === 'ERR_JWKS_NO_MATCHING_KEY');
  assert.equal(p.state.fetches, 2, 'no refresh inside the cool-down');
  now = 1000 + COOLDOWN_MS;
  await assert.rejects(verify(set, await c.sign()), (e: { code?: string }) => e.code === 'ERR_JWKS_NO_MATCHING_KEY');
  assert.equal(p.state.fetches, 3);
});
