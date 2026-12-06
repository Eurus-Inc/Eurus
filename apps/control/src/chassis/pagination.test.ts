// Tests for pagination.ts: cursors must round-trip, and any forged, foreign or edited cursor must be refused.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { encodeCursor, pageOf, parsePage } from './pagination';
import { Problem } from './problem';

const SECRET = 'test-secret';

function rejects(fn: () => unknown): void {
  assert.throws(fn, (e: unknown) => e instanceof Problem && e.getStatus() === 400);
}

test('a cursor round-trips', () => {
  const cursor = encodeCursor(SECRET, 'datasets', '2026-01-01T00:00:00.000001Z', 'abc');
  assert.deepEqual(parsePage(SECRET, 'datasets', '10', cursor), {
    limit: 10,
    after: { t: '2026-01-01T00:00:00.000001Z', id: 'abc' },
  });
});

test('default limit is 25 and there is no cursor', () => {
  assert.deepEqual(parsePage(SECRET, 'datasets'), { limit: 25, after: null });
});

test('limit must be an integer from 1 to 100', () => {
  for (const bad of ['0', '101', '-1', '2.5', 'abc', '']) rejects(() => parsePage(SECRET, 'datasets', bad));
  assert.equal(parsePage(SECRET, 'datasets', '100').limit, 100);
  assert.equal(parsePage(SECRET, 'datasets', '1').limit, 1);
});

test('a tampered cursor is rejected', () => {
  const [body, sig] = encodeCursor(SECRET, 'datasets', 't', 'id').split('.');
  const forged = Buffer.from(JSON.stringify({ k: 'datasets', t: 't', id: 'other' })).toString('base64url');
  rejects(() => parsePage(SECRET, 'datasets', undefined, `${forged}.${sig}`));
  rejects(() => parsePage(SECRET, 'datasets', undefined, `${body}.bad`));
  rejects(() => parsePage(SECRET, 'datasets', undefined, body));
});

test('a cursor signed with another secret is rejected', () => {
  rejects(() => parsePage(SECRET, 'datasets', undefined, encodeCursor('other-secret', 'datasets', 't', 'id')));
});

test('a cursor from another list is rejected', () => {
  rejects(() => parsePage(SECRET, 'messages', undefined, encodeCursor(SECRET, 'datasets', 't', 'id')));
});

test('pageOf returns a next cursor only when there is another row', () => {
  const rows = [1, 2, 3].map((n) => ({ id: `id${n}`, t: `t${n}` }));
  const more = pageOf(SECRET, 'datasets', rows, 2, (r) => r);
  assert.equal(more.items.length, 2);
  assert.deepEqual(parsePage(SECRET, 'datasets', undefined, more.page.nextCursor!).after, { t: 't2', id: 'id2' });
  const last = pageOf(SECRET, 'datasets', rows.slice(0, 2), 2, (r) => r);
  assert.equal(last.page.nextCursor, null);
});
