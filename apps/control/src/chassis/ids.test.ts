// Tests for ids.ts: a UUIDv7 has the right bits, carries its creation time, and sorts by it.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { isUuid, uuid7 } from './ids';

test('uuid7 has version 7, the RFC variant and the timestamp in the first 48 bits', () => {
  const now = 1_700_000_000_123;
  const id = uuid7(now);
  assert.ok(isUuid(id));
  assert.equal(id[14], '7');
  assert.ok('89ab'.includes(id[19]));
  assert.equal(parseInt(id.replace(/-/g, '').slice(0, 12), 16), now);
});

test('uuid7 values sort by creation time', () => {
  const ids = [3000, 1000, 2000].map((t) => uuid7(t));
  assert.deepEqual([...ids].sort(), [ids[1], ids[2], ids[0]]);
});

test('isUuid rejects things that are not UUIDs', () => {
  for (const v of ['', 'nope', 42, null, undefined, '00000000-0000-0000-0000-00000000000', 'g0000000-0000-7000-8000-000000000000']) {
    assert.equal(isUuid(v), false, String(v));
  }
});
