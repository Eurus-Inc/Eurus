// The sign-in provider's public keys (its "JWKS", JSON Web Key Set), kept so that a provider outage does not log
// everybody out (review item M1, decisions D-2a and D-2i).
//
// jose's own remote key set forgets its keys when its cache expires; if the provider is down at that moment, every
// token fails as if it were forged, and every request waits for a fetch that will fail. This class keeps the LAST
// GOOD key list and keeps using it for a bounded time while the provider is unreachable:
//   - refresh every REFRESH_MS; on failure keep serving the old keys for up to MAX_STALE_MS after they were fetched;
//   - after a failed fetch, do not try again for BACKOFF_MS (requests use the old keys or fail fast meanwhile);
//   - only one fetch runs at a time, however many requests are waiting;
//   - a token signed with a key id we have not seen triggers one early refresh (the provider rotated its keys), at
//     most once per COOLDOWN_MS so a stream of junk tokens cannot make us hammer the provider.
// When no usable keys exist at all, it throws KeysUnavailableError, which the guard turns into 503 "try later",
// never into 401 "your token is bad". (LiteLLM and Onyx handle a provider outage the same way.)

import { createLocalJWKSet, JSONWebKeySet, JWTHeaderParameters, FlattenedJWSInput } from 'jose';
import type { KeyObject } from 'node:crypto';

export const REFRESH_MS = 10 * 60_000;
export const MAX_STALE_MS = 60 * 60_000;
export const BACKOFF_MS = 10_000;
export const COOLDOWN_MS = 30_000;
export const FETCH_TIMEOUT_MS = 5_000;

/** The keys could not be obtained. Our side (or the provider's) is at fault, not the caller's token. */
export class KeysUnavailableError extends Error {
  constructor(reason: string) {
    super(`signing keys unavailable: ${reason}`);
    this.name = 'KeysUnavailableError';
  }
}

type Fetcher = (url: string) => Promise<JSONWebKeySet>;

/** Fetches and sanity-checks a key list. Anything that is not `{ keys: [...] }` counts as a failed fetch. */
async function fetchJwks(url: string): Promise<JSONWebKeySet> {
  const res = await fetch(url, { signal: AbortSignal.timeout(FETCH_TIMEOUT_MS), headers: { accept: 'application/json' } });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const body = (await res.json()) as unknown;
  if (!body || typeof body !== 'object' || !Array.isArray((body as JSONWebKeySet).keys)) throw new Error('not a key set');
  return body as JSONWebKeySet;
}

export class ResilientKeySet {
  private local: ReturnType<typeof createLocalJWKSet> | null = null;
  private fetchedAt = 0;
  private lastFailureAt = -Infinity;
  private lastForcedAt = -Infinity;
  private inFlight: Promise<void> | null = null;

  constructor(
    private readonly url: string,
    private readonly fetcher: Fetcher = fetchJwks,
    private readonly now: () => number = Date.now,
    private readonly onEvent: (message: string) => void = () => undefined,
  ) {}

  /** The function jose calls to find the key for a token. */
  readonly getKey = async (header: JWTHeaderParameters, token: FlattenedJWSInput): Promise<KeyObject | CryptoKey> => {
    if (!this.local || this.now() - this.fetchedAt >= REFRESH_MS) await this.refresh(false);
    this.assertUsable();
    try {
      return await this.local!(header, token);
    } catch (err) {
      // An unknown key id may mean the provider rotated its keys since our last fetch: look once more, then decide.
      if ((err as { code?: string }).code === 'ERR_JWKS_NO_MATCHING_KEY' && this.now() - this.lastForcedAt >= COOLDOWN_MS) {
        this.lastForcedAt = this.now();
        await this.refresh(true);
        this.assertUsable();
        return this.local!(header, token);
      }
      throw err;
    }
  };

  /** True when keys are present and younger than the stale limit. */
  private assertUsable(): void {
    if (!this.local) throw new KeysUnavailableError('never fetched');
    if (this.now() - this.fetchedAt > MAX_STALE_MS) throw new KeysUnavailableError('last good keys are too old');
  }

  /** Fetches new keys unless a fetch failed very recently. Never throws: a failure just leaves the old keys in place. */
  private async refresh(forced: boolean): Promise<void> {
    if (!forced && this.now() - this.lastFailureAt < BACKOFF_MS) return;
    this.inFlight ??= (async () => {
      try {
        const jwks = await this.fetcher(this.url);
        this.local = createLocalJWKSet(jwks);
        this.fetchedAt = this.now();
      } catch (err) {
        this.lastFailureAt = this.now();
        this.onEvent(
          this.local
            ? `key list refresh failed, still using keys fetched ${Math.round((this.now() - this.fetchedAt) / 1000)}s ago: ${(err as Error).message}`
            : `key list fetch failed and no keys are cached: ${(err as Error).message}`,
        );
      } finally {
        this.inFlight = null;
      }
    })();
    await this.inFlight;
  }
}
