import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { loadConfig } from './config';
import { LocalDiskObjectStore } from './objectstore';

const dir = mkdtempSync(join(tmpdir(), 'eurus-store-test-'));
const store = new LocalDiskObjectStore({ ...loadConfig(), objectDir: dir });

test('stores, reads back and removes an object', async () => {
  await store.put('t-abc/ds/doc1', Buffer.from('hello'));
  assert.equal((await store.get('t-abc/ds/doc1')).toString(), 'hello');
  await store.remove('t-abc/ds/doc1');
  await assert.rejects(store.get('t-abc/ds/doc1'));
  await store.remove('t-abc/ds/doc1'); // removing twice is fine
});

test('a key that points outside the root is refused', async () => {
  await assert.rejects(store.put('../escape', Buffer.from('x')), /invalid object key/);
  await assert.rejects(store.get('t-abc/../../etc/passwd'), /invalid object key/);
  rmSync(dir, { recursive: true, force: true });
});
