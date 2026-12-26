// Whole-app tests: the real app (all modules and the chassis) starts against the real database, and requests are
// sent to it in memory, without opening a network port. These cover what only shows up with everything wired
// together: request ids and log lines, error bodies, readiness, unknown query parameters, proxies and shutdown order.
import 'reflect-metadata';
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { tenantResourceNames } from './chassis/tenant-context';
import { Db } from './chassis/db';
import { Lifecycle } from './chassis/lifecycle';
import { startApp } from './testkit';

type Kit = Awaited<ReturnType<typeof startApp>>;
let kit: Kit;

/** Captures the JSON log lines written while `fn` runs. */
async function captureLogs(fn: () => Promise<unknown>): Promise<Record<string, unknown>[]> {
  const lines: string[] = [];
  const original = process.stdout.write.bind(process.stdout);
  process.stdout.write = ((chunk: string | Uint8Array) => {
    lines.push(String(chunk));
    return true;
  }) as typeof process.stdout.write;
  try {
    await fn();
  } finally {
    process.stdout.write = original;
  }
  return lines
    .flatMap((l) => l.split('\n'))
    .filter((l) => l.startsWith('{'))
    .map((l) => JSON.parse(l));
}

before(async () => {
  // Access-log lines are written at "info"; the test scripts default to "warn" to keep output quiet.
  process.env.EURUS_CONTROL_LOG_LEVEL = 'info';
  kit = await startApp();
});

after(async () => {
  await kit.close();
});

test('liveness answers', async () => {
  const res = await kit.call('GET', '/healthz/live');
  assert.equal(res.status, 200);
  assert.deepEqual(res.json, { status: 'ok' });
});

test('public readiness reaches the real database and says only "ok"', async () => {
  const res = await kit.call('GET', '/healthz/ready');
  assert.equal(res.status, 200);
  assert.deepEqual(res.json, { status: 'ok' });
});

test('readiness details need a platform administrator and list all ten control-plane modules', async () => {
  assert.equal((await kit.call('GET', '/healthz/ready/details')).status, 401);
  const tenant = await kit.createTenant(['OrgAdmin']);
  assert.equal((await kit.call('GET', '/healthz/ready/details', { token: await tenant.token() })).status, 403);
  const res = await kit.call('GET', '/healthz/ready/details', { token: await kit.platformToken() });
  assert.equal(res.status, 200);
  assert.deepEqual(
    res.json.modules.map((m: { name: string }) => m.name),
    ['tenant', 'identity', 'dataset', 'assistant', 'conversation', 'governance', 'notification', 'analytics', 'liveagent', 'workflow'],
  );
  assert.equal(typeof res.json.pool.total, 'number');
});

test('start-up created the platform schema', async () => {
  const rows = await kit.app.get(Db).platformQuery(`SELECT 1 FROM information_schema.schemata WHERE schema_name = 'platform'`);
  assert.equal(rows.rowCount, 1);
});

test('unknown routes return problem+json with a URN type and the request id', async () => {
  const res = await kit.call('GET', '/api/v1/nope');
  assert.equal(res.status, 404);
  assert.match(String(res.headers['content-type']), /application\/problem\+json/);
  assert.equal(res.json.code, 'EUR-API-0404');
  assert.equal(res.json.type, 'urn:eurus:error:EUR-API-0404');
  assert.equal(res.json.requestId, res.headers['x-request-id'], 'the body and the header carry the same id');
});

test('every response carries a request id; a well-formed inbound id is kept, anything else is replaced', async () => {
  const own = await kit.call('GET', '/healthz/live');
  assert.match(String(own.headers['x-request-id']), /^[0-9a-f-]{36}$/, 'we made a UUIDv7');
  const kept = await kit.call('GET', '/healthz/live', { headers: { 'x-request-id': 'gateway-abc-12345' } });
  assert.equal(kept.headers['x-request-id'], 'gateway-abc-12345');
  for (const bad of ['short', 'has space inside it', 'x'.repeat(200), 'line\\nbreak-injected']) {
    const res = await kit.call('GET', '/healthz/live', { headers: { 'x-request-id': bad } });
    assert.notEqual(res.headers['x-request-id'], bad, bad);
  }
});

test('the anonymous-body 401 answer uses the same problem shape', async () => {
  const res = await kit.call('POST', '/api/v1/datasets', { body: { name: 'x' } });
  assert.equal(res.status, 401);
  assert.equal(res.json.type, 'urn:eurus:error:EUR-API-0401');
  assert.equal(res.json.requestId, res.headers['x-request-id']);
});

test('an unknown query parameter is refused instead of silently ignored', async () => {
  const t = await kit.createTenant(['OrgAdmin']);
  const ok = await kit.call('GET', '/api/v1/datasets?limit=5', { token: await t.token() });
  assert.equal(ok.status, 200);
  const res = await kit.call('GET', '/api/v1/datasets?limit=5&statsu=failed', { token: await t.token() });
  assert.equal(res.status, 400);
  assert.deepEqual(res.json.errors, [{ code: 'unknown_parameter', message: 'Unknown query parameter "statsu"' }]);
  // A route that declares nothing accepts nothing.
  assert.equal((await kit.call('GET', '/healthz/ready?verbose=1')).status, 400);
});

test('log lines carry the request id, and the user and tenant once the token is verified', async () => {
  const t = await kit.createTenant(['OrgAdmin']);
  let requestId = '';
  const lines = await captureLogs(async () => {
    const res = await kit.call('GET', '/api/v1/orgs/current', { token: await t.token(['OrgAdmin'], 'user-for-logs') });
    requestId = String(res.headers['x-request-id']);
  });
  const access = lines.find((l) => l.scope === 'http' && l.request_id === requestId);
  assert.ok(access, 'an access-log line was written for the request');
  assert.equal(access.tenant, t.orgKey);
  assert.equal(access.user_id, 'user-for-logs');
  assert.equal(access.status, 200);
  assert.equal(access.path, '/api/v1/orgs/current');
});

test('without trusted proxies, X-Forwarded-For is ignored for the client address', async () => {
  const lines = await captureLogs(() => kit.call('GET', '/api/v1/nope', { headers: { 'x-forwarded-for': '203.0.113.9' } }));
  const access = lines.find((l) => l.scope === 'http' && l.path === '/api/v1/nope');
  assert.equal(access?.ip, '127.0.0.1');
});

test('with a trusted proxy configured, its X-Forwarded-For gives the real client address', async () => {
  process.env.EURUS_CONTROL_TRUSTED_PROXIES = '127.0.0.1';
  const proxied = await startApp();
  try {
    const lines = await captureLogs(() => proxied.call('GET', '/api/v1/nope', { headers: { 'x-forwarded-for': '203.0.113.9' } }));
    const access = lines.find((l) => l.scope === 'http' && l.path === '/api/v1/nope');
    assert.equal(access?.ip, '203.0.113.9');
  } finally {
    delete process.env.EURUS_CONTROL_TRUSTED_PROXIES;
    await proxied.close();
  }
});

test('shutdown: readiness turns 503 first, the web server closes next, and the database pool closes last', async () => {
  const second = await startApp();
  const order: string[] = [];
  const adapter = second.app.getHttpAdapter();
  const closeHttp = adapter.close.bind(adapter);
  adapter.close = async () => {
    // At the moment the web server starts closing, the app must already be draining (readiness 503).
    order.push(second.app.get(Lifecycle).draining ? 'http-closing-while-draining' : 'http-closing-NOT-draining');
    await closeHttp();
    order.push('http-closed');
  };
  const db = second.app.get(Db);
  const closeDb = db.close.bind(db);
  db.close = async () => {
    order.push('db-closing');
    await closeDb();
  };
  await second.close();
  assert.deepEqual(order, ['http-closing-while-draining', 'http-closed', 'db-closing']);
});

test('tenant resource names follow the naming convention', () => {
  assert.deepEqual(tenantResourceNames('acme'), {
    postgresSchema: 't_acme',
    neo4jTenantId: 'acme',
    objectPrefix: 't-acme',
    redisPrefix: 'eurus:acme:',
  });
  assert.throws(() => tenantResourceNames('Bad Key'));
});
