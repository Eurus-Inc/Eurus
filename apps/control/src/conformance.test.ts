// The shared conformance cases in contracts/conformance/ (decision 0015, D-5g), run against the control plane.
//
// The AI plane runs the same files (apps/ai/tests/test_conformance.py). A security or wire rule is written there once,
// as data, so the two implementations cannot quietly drift apart: a case that one app passes and the other fails is a
// bug in one of them. This file only interprets the cases; it adds no rules of its own.
import 'reflect-metadata';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { AddressInfo } from 'node:net';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import { generateKeyPair, SignJWT } from 'jose';
import { startApp, ISSUER } from './testkit';
import { CONFIG, Config } from './chassis/config';
import { Db } from './chassis/db';
import { uuid7 } from './chassis/ids';
import { Outbox, PermanentError } from './chassis/outbox';

// Tests run from apps/control/dist, so the repository root is three levels up.
const CASES = join(__dirname, '../../../contracts/conformance');
const load = (name: string) => JSON.parse(readFileSync(join(CASES, name), 'utf8'));

const TENANT_ROUTE = '/api/v1/orgs/current';
const PLATFORM_ROUTE = '/healthz/ready/details';
const UUID7 = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

type Kit = Awaited<ReturnType<typeof startApp>>;
let kit: Kit;
/** A second app whose key list (JWKS) URL points at a port nothing listens on, with nothing cached. */
let outage: Kit;

before(async () => {
  kit = await startApp();
  const server = createServer();
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', () => r()));
  const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/jwks`;
  await new Promise<void>((r) => server.close(() => r()));
  process.env.EURUS_PLATFORM_OIDC_JWKS_URL = url;
  try {
    outage = await startApp();
  } finally {
    delete process.env.EURUS_PLATFORM_OIDC_JWKS_URL;
  }
});
after(async () => {
  await outage?.close();
  await kit?.close();
});

// ---------------------------------------------------------------- tokens.json

const b64url = (v: unknown) => Buffer.from(JSON.stringify(v)).toString('base64url');

/** "now", "now+600", "now-7200" (seconds) as a NumericDate. */
function time(v: unknown): unknown {
  if (typeof v !== 'string' || !v.startsWith('now')) return v;
  return Math.floor(Date.now() / 1000) + (v === 'now' ? 0 : Number(v.slice(3)));
}

async function mint(claims: Record<string, unknown>, sign: string | undefined): Promise<string> {
  const payload: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(claims)) if (v !== null) payload[k] = time(v);
  if (sign === 'none') return `${b64url({ alg: 'none', typ: 'JWT' })}.${b64url(payload)}.`;
  if (sign === 'hs256') {
    // The classic confusion attack: the "secret" is the server's public key text.
    return new SignJWT(payload).setProtectedHeader({ alg: 'HS256' }).sign(new TextEncoder().encode(kit.publicPem));
  }
  const key = sign === 'other_key' ? (await generateKeyPair('ES256')).privateKey : kit.privateKey;
  return new SignJWT(payload).setProtectedHeader({ alg: 'ES256' }).sign(key);
}

const tokens = load('tokens.json');
for (const c of tokens.cases) {
  test(`conformance tokens: ${c.name}`, async () => {
    const app = c.keys === 'unavailable' ? outage : kit;
    // Every case gets its own organisation in the state the case asks for, so no cached answer leaks between cases.
    const org = await kit.createTenant();
    let orgKey = org.orgKey;
    let orgId = org.orgId;
    if (c.org === 'disabled') await kit.pool.query("UPDATE platform.orgs SET status = 'disabled' WHERE org_key = $1", [orgKey]);
    if (c.org === 'missing') orgKey = `zz${Math.random().toString(36).slice(2, 10)}`;
    if (c.org === 'missing' || c.org === 'other_id') orgId = uuid7();
    const fill = (v: unknown) =>
      v === '$issuer'
        ? ISSUER
        : v === '$user'
          ? uuid7()
          : v === '$orgKey'
            ? orgKey
            : v === '$orgId'
              ? orgId
              : v === '$nowText'
                ? String(Math.floor(Date.now() / 1000))
                : v === '$orgIdNewline'
                  ? `${orgId}\n`
                  : v;
    const claims: Record<string, unknown> = {};
    for (const [k, v] of Object.entries({ ...tokens.base.claims, ...(c.claims ?? {}) })) claims[k] = fill(v);

    const headers: Record<string, string> = {};
    if (c.authorization === undefined) headers.authorization = `Bearer ${await mint(claims, c.sign)}`;
    else if (c.authorization !== null) headers.authorization = c.authorization;
    const res = await app.call('GET', c.route === 'platform' ? PLATFORM_ROUTE : TENANT_ROUTE, { headers });

    assert.equal(res.status, c.expect.status, `status (body: ${JSON.stringify(res.json)})`);
    if (c.expect.code) assert.equal(res.json?.code, c.expect.code);
    if (c.expect.retryAfter) assert.ok(Number(res.headers['retry-after']) > 0, 'Retry-After is present');
  });
}

// ---------------------------------------------------------------- request-id.json

for (const c of load('request-id.json').cases) {
  test(`conformance request id: ${c.name}`, async () => {
    const res = await kit.call('GET', '/api/v1/no-such-route', { headers: c.header === null ? {} : { 'x-request-id': c.header } });
    const id = String(res.headers['x-request-id']);
    if (c.kept) assert.equal(id, c.header);
    else assert.match(id, UUID7, 'replaced by a fresh UUIDv7');
    assert.equal(res.json.requestId, id, 'the error body repeats it');
  });
}

// ---------------------------------------------------------------- problem.json

for (const c of load('problem.json').cases) {
  test(`conformance problem: ${c.name}`, async () => {
    const fill = (v: string) => v.replace('$tenantRoute', TENANT_ROUTE);
    const app = c.request.keys === 'unavailable' ? outage : kit;
    const headers: Record<string, string> = {};
    if (c.request.keys === 'unavailable') headers.authorization = `Bearer ${await mint({ ...tokens.base.claims, iss: ISSUER, sub: 'u', 'eurus.tid': 'acme', 'eurus.oid': uuid7() }, undefined)}`;
    const res = await app.call(c.request.method, fill(c.request.path), { headers });
    const e = c.expect;
    assert.equal(res.status, e.status);
    assert.match(String(res.headers['content-type']), new RegExp(`^${e.contentType.replace('+', '\\+')}`));
    for (const k of ['type', 'code', 'title']) assert.equal(res.json[k], e[k], k);
    assert.equal(res.json.status, e.status);
    assert.equal(res.json.instance, fill(e.instance));
    const allowed = new Set([...e.members, ...e.optional]);
    for (const m of e.members) assert.ok(m in res.json, `member ${m} is present`);
    for (const m of Object.keys(res.json)) assert.ok(allowed.has(m), `member ${m} is allowed`);
    if (e.retryAfterHeader) assert.ok(Number(res.headers['retry-after']) > 0);
  });
}

// ---------------------------------------------------------------- outbox.json (the one-transaction path only)

interface Delivery {
  state: string;
  attempts: number;
  last_error: string | null;
  claim_token: string | null;
  due_in: number;
}

let effectsReady = false;
for (const [i, c] of load('outbox.json').cases.entries()) {
  if (!c.paths.includes('short')) continue;
  test(`conformance outbox (short path): ${c.name}`, async () => {
    const db = kit.app.get(Db);
    if (!effectsReady) {
      // Where a handler records its effect, in the delivery's own transaction. Test-only; never part of the app.
      await kit.pool.query('CREATE TABLE IF NOT EXISTS public.conformance_effects (event_id uuid NOT NULL, worker text NOT NULL)');
      effectsReady = true;
    }
    const a = await kit.createTenant();
    const b = await kit.createTenant();
    const fill = (v: string) => v.replaceAll('$otherOrgKey', b.orgKey).replaceAll('$orgKey', a.orgKey);
    // A type and a consumer of its own, so earlier cases' events can never reach this case's consumer.
    const suffix = `c${i}${Math.random().toString(36).slice(2, 8)}`;
    const type = `eurus.conformance.${suffix}.v1`;
    const consumer = `conformance-${suffix}`;
    const outbox = new Outbox(db, kit.app.get<Config>(CONFIG));
    let behaviour = 'ok';
    let handlerCalls = 0;
    outbox.consume(consumer, [type], async (event, tx) => {
      handlerCalls++;
      await tx.query('INSERT INTO public.conformance_effects (event_id, worker) VALUES ($1, $2)', [event.id, 'short']);
      if (behaviour === 'fail') throw new Error('transient failure');
      if (behaviour === 'permanent') throw new PermanentError('can never succeed');
    });

    let eventId = '';
    const delivery = async (): Promise<Delivery> =>
      (
        await kit.pool.query(
          `SELECT state, attempts, last_error, claim_token, EXTRACT(EPOCH FROM available_at - now())::float AS due_in
             FROM platform.outbox_deliveries WHERE consumer = $1 AND event_id = $2`,
          [consumer, eventId],
        )
      ).rows[0];
    try {
      for (const s of c.steps) {
        if (s.do === 'insert_event') {
          eventId = uuid7();
          await kit.pool.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES ($1, $2, $3, $4, $5)', [
            eventId,
            fill(s.orgKey),
            type,
            fill(s.subject),
            '{}',
          ]);
        } else if (s.do === 'run') {
          behaviour = s.handler;
          await outbox.pollAll();
        } else if (s.do === 'make_due') {
          await kit.pool.query('UPDATE platform.outbox_deliveries SET available_at = now() WHERE consumer = $1 AND event_id = $2', [consumer, eventId]);
        } else if (s.do === 'lease_externally') {
          // Enrol the delivery as a lease-path worker holding it would leave it (a pass here would simply apply it).
          await kit.pool.query(
            `INSERT INTO platform.outbox_deliveries (consumer, event_id, available_at, claim_token, claimed_by, claimed_at, attempts)
             VALUES ($1, $2, now() + interval '60 seconds', gen_random_uuid(), 'another-worker', now(), 1)`,
            [consumer, eventId],
          );
        } else if (s.do === 'expect') {
          const d = await delivery();
          const effects = (await kit.pool.query('SELECT count(*)::int AS n FROM public.conformance_effects WHERE event_id = $1', [eventId])).rows[0].n;
          const num = (v: unknown) => (typeof v === 'object' && v !== null ? (v as Record<string, number>).short : v);
          if (s.state !== undefined) assert.equal(d.state, s.state, 'state');
          if (s.attempts !== undefined) assert.equal(d.attempts, num(s.attempts), 'attempts');
          if (s.effects !== undefined) assert.equal(effects, s.effects, 'committed effects');
          if (s.handlerCalls !== undefined) assert.equal(handlerCalls, s.handlerCalls, 'handler calls');
          if (s.lastError === null) assert.equal(d.last_error, null, 'last error cleared');
          if (s.lastErrorStartsWith !== undefined) assert.ok(d.last_error?.startsWith(s.lastErrorStartsWith), `last error "${d.last_error}"`);
          if (s.lastErrorContains !== undefined) assert.ok(d.last_error?.includes(s.lastErrorContains), `last error "${d.last_error}"`);
          if (s.claimToken === null) assert.equal(d.claim_token, null, 'claim token');
          if (s.backoffSeconds !== undefined) {
            assert.ok(d.due_in >= s.backoffSeconds - 2 && d.due_in <= s.backoffSeconds + 1, `back-off ${d.due_in}s, expected ${s.backoffSeconds}s`);
          }
        } else {
          assert.fail(`step "${s.do}" belongs to the lease path, which the control plane does not implement`);
        }
      }
    } finally {
      await kit.pool.query('DELETE FROM public.conformance_effects WHERE event_id = $1', [eventId]);
      await kit.pool.query('DELETE FROM platform.outbox_deliveries WHERE consumer = $1', [consumer]);
      await kit.pool.query('DELETE FROM platform.outbox_consumers WHERE name = $1', [consumer]);
      await kit.pool.query('DELETE FROM platform.outbox WHERE type = $1', [type]);
    }
  });
}
