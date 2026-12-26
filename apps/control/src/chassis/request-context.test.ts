// Tests for request-context.ts and lifecycle.ts: request ids, the JSON logger's allow-list, the context surviving
// async work, and the shutdown deadline. No database or server is needed.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { armShutdownDeadline, Lifecycle } from './lifecycle';
import { AppLogger, currentRequest, LogFields, requestIdFrom, runWithRequest } from './request-context';

test('an inbound request id is kept only if it looks like an id', () => {
  assert.equal(requestIdFrom('abc-123_xyz:9'), 'abc-123_xyz:9');
  for (const bad of [undefined, '', 'short', 'with space here', 'line\nbreak-1234', 'x'.repeat(129), ['an', 'array']]) {
    const id = requestIdFrom(bad);
    assert.notEqual(id, bad);
    assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/, 'a fresh UUIDv7 replaces it');
  }
});

test('the context follows the request through async work, and is gone outside it', async () => {
  assert.equal(currentRequest(), undefined);
  await runWithRequest({ requestId: 'req-00000001' }, async () => {
    await new Promise((r) => setTimeout(r, 5));
    assert.equal(currentRequest()?.requestId, 'req-00000001');
  });
  assert.equal(currentRequest(), undefined);
});

test('log lines are JSON with the request context, and only allow-listed fields', () => {
  const out: string[] = [];
  const log = new AppLogger('info', (l) => out.push(l));
  runWithRequest({ requestId: 'req-00000002', userId: 'u1', orgKey: 'acme' }, () => {
    const fields = { method: 'GET', status: 200, password: 'hunter2', body: { secret: 1 } } as unknown as LogFields;
    log.emit('info', 'http', 'request finished', fields);
  });
  const line = JSON.parse(out[0]);
  // The MBD field names (§5.9.10), the same in the AI plane (decision 0015, D-5n).
  assert.equal(line.request_id, 'req-00000002');
  assert.equal(line.user_id, 'u1');
  assert.equal(line.tenant, 'acme');
  assert.equal(line.service, 'eurus-control');
  for (const k of ['timestamp', 'level', 'version', 'env', 'region', 'msg']) assert.ok(k in line, `${k} is on every line`);
  assert.equal(line.method, 'GET');
  assert.equal(line.status, 200);
  assert.ok(!('password' in line) && !('body' in line), 'unknown fields are dropped');
});

test('lines below the configured level are not written; Nest-style calls carry their scope and stack', () => {
  const out: string[] = [];
  const log = new AppLogger('warn', (l) => out.push(l));
  log.log('info is hidden', 'Chassis');
  log.warn('a warning', 'Chassis');
  log.error('it broke', 'Error: it broke\n    at somewhere', 'Outbox');
  assert.equal(out.length, 2);
  assert.equal(JSON.parse(out[0]).scope, 'Chassis');
  const err = JSON.parse(out[1]);
  assert.equal(err.scope, 'Outbox');
  assert.match(err.msg, /at somewhere/);
});

test('draining starts with the first shutdown hook and stays on', () => {
  const l = new Lifecycle();
  assert.equal(l.draining, false);
  l.onModuleDestroy();
  l.startDraining();
  assert.equal(l.draining, true);
});

test('the shutdown deadline exits the process if shutdown hangs past the grace period', async () => {
  const exits: number[] = [];
  const remove = armShutdownDeadline(50, (code) => exits.push(code));
  try {
    process.emit('SIGTERM');
    await new Promise((r) => setTimeout(r, 120));
    assert.deepEqual(exits, [1]);
  } finally {
    remove();
  }
});
