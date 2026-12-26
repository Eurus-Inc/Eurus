// Tests for config.ts. Each test passes its own environment object, so nothing depends on the shell running the tests.
// The point being proved: without EURUS_DEV_DEFAULTS=1 the app refuses to start on missing, weak or development
// values (fail closed), and it reports every problem in one message.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadConfig, MIN_SECRET_LENGTH } from './config';

const strong = 's'.repeat(MIN_SECRET_LENGTH);
/** A complete, valid production environment. Tests remove or break one thing at a time. */
const prod = {
  NODE_ENV: 'production',
  EURUS_CONTROL_CURSOR_SECRET: strong,
  EURUS_PLATFORM_POSTGRES_URL: 'postgresql://app:secret@db.internal:5432/eurus',
  EURUS_PLATFORM_OIDC_ISSUER: 'https://issuer.example',
  EURUS_PLATFORM_OIDC_JWKS_URL: 'https://issuer.example/jwks',
  EURUS_PLATFORM_ENVIRONMENT: 'prod',
};
const env = (e: Record<string, string | undefined>) => e as NodeJS.ProcessEnv;

test('a complete production environment loads, and the result cannot be changed', () => {
  const c = loadConfig(env(prod));
  assert.equal(c.cursorSecret, strong);
  assert.deepEqual(c.db, { poolMax: 20, statementTimeoutMs: 15_000, idleInTransactionTimeoutMs: 30_000, connectTimeoutMs: 5_000, lockTimeoutMs: 3_000 });
  assert.equal(c.environment, 'prod');
  assert.equal(c.shutdownGraceMs, 25_000);
  assert.deepEqual(c.trustedProxies, []);
  assert.ok(Object.isFrozen(c) && Object.isFrozen(c.db));
});

test('without NODE_ENV and without the dev switch it is STILL strict (forgetting a variable cannot enable dev defaults)', () => {
  assert.throws(() => loadConfig(env({})), /EURUS_PLATFORM_POSTGRES_URL must be set/);
});

test('every problem is reported in one error, not one at a time', () => {
  try {
    loadConfig(env({}));
    assert.fail('should have thrown');
  } catch (e) {
    const msg = (e as Error).message;
    for (const name of ['EURUS_PLATFORM_POSTGRES_URL', 'EURUS_CONTROL_CURSOR_SECRET', 'EURUS_PLATFORM_OIDC_ISSUER', 'EURUS_PLATFORM_OIDC_JWKS_URL']) {
      assert.match(msg, new RegExp(name), name);
    }
  }
});

test('a short signing secret is refused', () => {
  assert.throws(() => loadConfig(env({ ...prod, EURUS_CONTROL_CURSOR_SECRET: 'x' })), /at least 32 characters/);
});

test('the published development values are refused outside dev mode', () => {
  const dev = loadConfig(env({ EURUS_DEV_DEFAULTS: '1' }));
  assert.throws(() => loadConfig(env({ ...prod, EURUS_CONTROL_CURSOR_SECRET: dev.cursorSecret })), /must not be the development value/);
  assert.throws(() => loadConfig(env({ ...prod, EURUS_PLATFORM_POSTGRES_URL: dev.postgresUrl })), /must not be the development value/);
});

test('a missing verification key is refused outside dev mode', () => {
  const { EURUS_PLATFORM_OIDC_JWKS_URL: _, ...noKey } = prod;
  assert.throws(() => loadConfig(env(noKey)), /JWKS_URL/);
  assert.doesNotThrow(() => loadConfig(env({ ...noKey, EURUS_PLATFORM_JWT_PUBLIC_KEY: 'pem text' })));
});

test('dev defaults apply only with EURUS_DEV_DEFAULTS=1, and never together with NODE_ENV=production', () => {
  const dev = loadConfig(env({ EURUS_DEV_DEFAULTS: '1' }));
  assert.match(dev.postgresUrl, /localhost/);
  assert.throws(() => loadConfig(env({ EURUS_DEV_DEFAULTS: '1', NODE_ENV: 'production' })), /not allowed when NODE_ENV=production/);
});

test('numbers are checked, so "abc" or an out-of-range value is an error instead of NaN', () => {
  assert.throws(() => loadConfig(env({ ...prod, EURUS_CONTROL_DB_POOL_MAX: 'abc' })), /EURUS_CONTROL_DB_POOL_MAX must be a whole number/);
  assert.throws(() => loadConfig(env({ ...prod, EURUS_CONTROL_DB_POOL_MAX: '0' })), /from 1 to 500/);
  assert.throws(() => loadConfig(env({ ...prod, EURUS_CONTROL_SHUTDOWN_GRACE_MS: '2.5' })), /whole number/);
  assert.equal(loadConfig(env({ ...prod, EURUS_CONTROL_DB_POOL_MAX: '7' })).db.poolMax, 7);
});

test('trusted proxies are read as a comma-separated list; an unknown log level is refused', () => {
  assert.deepEqual(loadConfig(env({ ...prod, EURUS_CONTROL_TRUSTED_PROXIES: '10.0.0.0/8, 192.168.1.5' })).trustedProxies, ['10.0.0.0/8', '192.168.1.5']);
  assert.throws(() => loadConfig(env({ ...prod, EURUS_CONTROL_LOG_LEVEL: 'loud' })), /EURUS_CONTROL_LOG_LEVEL/);
});
