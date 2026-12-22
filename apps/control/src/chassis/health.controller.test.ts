// Tests for health.controller.ts. The database is replaced by a stub that can be made to fail or to look saturated,
// because a real database cannot be switched off on demand inside a test. A fake clock drives the saturation window.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Db } from './db';
import { HealthController, SATURATION_WINDOW_MS, SaturationWatch } from './health.controller';
import { Lifecycle } from './lifecycle';
import { Migrator } from './migrate';
import { Outbox } from './outbox';
import { Problem } from './problem';

function controller(opts: { ping?: () => Promise<void>; waiting?: () => number; failures?: Record<string, string> } = {}) {
  const db = { ping: opts.ping ?? (async () => undefined), stats: () => ({ total: 1, idle: 1, waiting: opts.waiting?.() ?? 0 }) } as unknown as Db;
  const migrator = { failures: () => opts.failures ?? {} } as unknown as Migrator;
  const lifecycle = new Lifecycle();
  const outbox = { backlog: async () => [{ consumer: 'dataset', pending: 2, parked: 1, oldestPendingSeconds: 30 }] } as unknown as Outbox;
  return { health: new HealthController(db, lifecycle, migrator, outbox), lifecycle };
}

const is503 = (e: unknown) => e instanceof Problem && e.getStatus() === 503 && e.code === 'EUR-API-0503';

test('readiness is 503 with an Eurus code when the database does not answer', async () => {
  const { health } = controller({ ping: async () => { throw new Error('connection refused'); } });
  await assert.rejects(health.ready(), is503);
});

test('readiness does not leak the database error text', async () => {
  const { health } = controller({ ping: async () => { throw new Error('password authentication failed for user eurus'); } });
  await assert.rejects(health.ready(), (e: unknown) => is503(e) && !(e as Problem).message.includes('password'));
});

test('public readiness says only "ok": no module list, versions or pool numbers', async () => {
  const { health } = controller();
  assert.deepEqual(await health.ready(), { status: 'ok' });
});

test('the details (platform admins only) include modules, pool, tenants that failed to migrate and the outbox backlog', async () => {
  const { health } = controller({ failures: { acme: 'boom' } });
  const d = await health.details();
  assert.equal(d.app, 'eurus-control');
  assert.ok(d.modules.length > 0);
  assert.deepEqual(d.pool, { total: 1, idle: 1, waiting: 0 });
  assert.deepEqual(d.tenantsUnavailable, { acme: 'boom' });
  assert.deepEqual(d.outbox, [{ consumer: 'dataset', pending: 2, parked: 1, oldestPendingSeconds: 30 }]);
});

test('readiness is 503 as soon as shutdown starts, even though the database still answers', async () => {
  const { health, lifecycle } = controller();
  await health.ready();
  lifecycle.onModuleDestroy(); // the first shutdown hook Nest runs
  await assert.rejects(health.ready(), (e: unknown) => is503(e) && (e as Problem).message === 'Shutting down');
});

test('readiness is 503 only after the pool has been saturated for the whole window, and recovers', async () => {
  let now = 0;
  let waiting = 2;
  const { health } = controller({ waiting: () => waiting });
  health.saturation = new SaturationWatch(() => now);
  await health.ready(); // waiting starts: not yet a problem
  now = SATURATION_WINDOW_MS - 1;
  await health.ready(); // just under the window
  now = SATURATION_WINDOW_MS;
  await assert.rejects(health.ready(), is503);
  waiting = 0;
  assert.deepEqual(await health.ready(), { status: 'ok' }, 'recovers as soon as nobody is waiting');
  waiting = 1;
  now += 1;
  await health.ready(); // a new burst starts its own window
});

test('liveness does not touch the database', () => {
  const { health } = controller({ ping: async () => { throw new Error('must not be called'); } });
  assert.deepEqual(health.live(), { status: 'ok' });
});
