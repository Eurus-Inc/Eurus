import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { startApp } from '../../testkit';

let kit: Awaited<ReturnType<typeof startApp>>;
let a: Awaited<ReturnType<typeof kit.createTenant>>;
let b: Awaited<ReturnType<typeof kit.createTenant>>;

before(async () => {
  kit = await startApp();
  a = await kit.createTenant();
  b = await kit.createTenant();
});
after(() => kit.close());

async function newDataset(t: typeof a, name = 'Policies') {
  const res = await kit.call('POST', '/api/v1/datasets', { token: await t.token(['DatasetAdmin']), body: { name } });
  assert.equal(res.status, 201);
  return res.json.datasetId as string;
}

test('create, read and list datasets within a tenant', async () => {
  const id = await newDataset(a);
  const got = await kit.call('GET', `/api/v1/datasets/${id}`, { token: await a.token(['User']) });
  assert.equal(got.status, 200);
  assert.equal(got.json.name, 'Policies');
  assert.deepEqual(got.json.counts, {});
  const list = await kit.call('GET', '/api/v1/datasets', { token: await a.token(['User']) });
  assert.ok(list.json.items.some((d: any) => d.datasetId === id));
});

test('a plain User cannot create datasets', async () => {
  const res = await kit.call('POST', '/api/v1/datasets', { token: await a.token(['User']), body: { name: 'x' } });
  assert.equal(res.status, 403);
});

test('another tenant cannot see, read or write into a dataset (404, not 403)', async () => {
  const id = await newDataset(a, 'Secret');
  const tb = await b.token(['OrgAdmin']);
  assert.equal((await kit.call('GET', `/api/v1/datasets/${id}`, { token: tb })).status, 404);
  const list = await kit.call('GET', '/api/v1/datasets', { token: tb });
  assert.ok(!list.json.items.some((d: any) => d.datasetId === id));
  const up = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=x.txt`, { token: tb, raw: Buffer.from('hi'), type: 'text/plain' });
  assert.equal(up.status, 404);
});

test('cursor pagination walks every dataset exactly once', async () => {
  const t = await kit.createTenant();
  for (const n of ['one', 'two', 'three', 'four', 'five']) await newDataset(t, n);
  const token = await t.token(['User']);
  const seen: string[] = [];
  let cursor: string | null = null;
  for (let i = 0; i < 5; i++) {
    const res: any = await kit.call('GET', `/api/v1/datasets?limit=2${cursor ? `&cursor=${cursor}` : ''}`, { token });
    seen.push(...res.json.items.map((d: any) => d.name));
    cursor = res.json.page.nextCursor;
    if (!cursor) break;
  }
  assert.deepEqual(seen, ['five', 'four', 'three', 'two', 'one']);
  assert.equal((await kit.call('GET', '/api/v1/datasets?cursor=forged.value', { token })).status, 400);
  assert.equal((await kit.call('GET', '/api/v1/datasets?limit=500', { token })).status, 400);
});

test('upload stores the file, records the document and queues an event in one step', async () => {
  const id = await newDataset(a);
  const res = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=leave.txt`, {
    token: await a.token(['DatasetAdmin']),
    raw: Buffer.from('Employees get 25 days of annual leave.'),
    type: 'text/plain',
  });
  assert.equal(res.status, 202);
  assert.equal(res.json.status, 'indexing');
  const { rows } = await kit.pool.query(
    "SELECT type, data FROM platform.outbox WHERE org_key = $1 AND data->>'documentId' = $2",
    [a.orgKey, res.json.documentId],
  );
  assert.equal(rows.length, 1);
  assert.equal(rows[0].type, 'eurus.dataset.document.uploaded.v1');
  assert.deepEqual(Object.keys(rows[0].data).sort(), ['contentVersion', 'datasetId', 'docType', 'documentId', 'objectKey', 'title']);
  const stored = readFileSync(join(kit.objectDir, `t-${a.orgKey}/${id}/${res.json.documentId}`), 'utf8');
  assert.equal(stored, 'Employees get 25 days of annual leave.');
});

test('uploading identical content again returns the existing document', async () => {
  const id = await newDataset(a);
  const opts = { token: await a.token(['DatasetAdmin']), raw: Buffer.from('same words'), type: 'text/plain' };
  const first = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=a.txt`, opts);
  const second = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=b.txt`, opts);
  assert.equal(first.status, 202);
  assert.equal(second.status, 200);
  assert.equal(second.json.documentId, first.json.documentId);
});

test('unsupported media types, empty files and a missing name are rejected', async () => {
  const id = await newDataset(a);
  const token = await a.token(['DatasetAdmin']);
  const bad = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=x.png`, { token, raw: Buffer.from('x'), type: 'image/png' });
  assert.equal(bad.status, 415);
  assert.equal(bad.json.code, 'EUR-DS-4151');
  const json = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=x`, { token, body: { a: 1 } });
  assert.equal(json.status, 415);
  assert.equal((await kit.call('POST', `/api/v1/datasets/${id}/documents?name=x.txt`, { token, raw: Buffer.alloc(0), type: 'text/plain' })).status, 400);
  assert.equal((await kit.call('POST', `/api/v1/datasets/${id}/documents`, { token, raw: Buffer.from('x'), type: 'text/plain' })).status, 400);
});

test('an indexed event from ingestion updates the document; a failed one records the error', async () => {
  const id = await newDataset(a);
  const token = await a.token(['DatasetAdmin']);
  const d1 = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=1.txt`, { token, raw: Buffer.from('one'), type: 'text/plain' })).json;
  const d2 = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=2.txt`, { token, raw: Buffer.from('two'), type: 'text/plain' })).json;
  const publish = (type: string, data: object) =>
    kit.pool.query(
      "INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4)",
      [a.orgKey, type, `${a.orgKey}/document/x`, JSON.stringify(data)],
    );
  await publish('eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: d1.documentId, chunkCount: 3, status: 'indexed' });
  await publish('eurus.ingestion.document.failed.v1', { datasetId: id, documentId: d2.documentId, errorCode: 'EUR-ING-1002', step: 'parse' });
  assert.ok((await kit.outbox.pollAll()) >= 2);
  assert.equal((await kit.outbox.pollAll()), 0, 'events are handled once');
  const one = await kit.call('GET', `/api/v1/datasets/${id}/documents/${d1.documentId}`, { token });
  assert.equal(one.json.status, 'indexed');
  assert.equal(one.json.chunkCount, 3);
  const two = await kit.call('GET', `/api/v1/datasets/${id}/documents/${d2.documentId}`, { token });
  assert.equal(two.json.status, 'failed');
  assert.equal(two.json.errorCode, 'EUR-ING-1002');
  const ds = await kit.call('GET', `/api/v1/datasets/${id}`, { token });
  assert.deepEqual(ds.json.counts, { indexed: 1, failed: 1 });
});

test('identical uploads sent at the same moment make one document, one file and one event', async () => {
  const { ObjectStore } = await import('../../chassis/objectstore');
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const token = await t.token(['DatasetAdmin']);
  const opts = { token, raw: Buffer.from('the same bytes, many times'), type: 'text/plain' };
  const N = 6;

  // Hold every request at the file-write step, which comes after the duplicate check and before the insert, until all
  // N have arrived: that forces the race instead of hoping for it.
  const store = kit.app.get(ObjectStore);
  const realPut = store.put.bind(store);
  let arrived = 0;
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  store.put = async (key: string, body: Buffer) => {
    if (++arrived === N) release();
    await gate;
    return realPut(key, body);
  };
  let results;
  try {
    results = await Promise.all(Array.from({ length: N }, (_, i) => kit.call('POST', `/api/v1/datasets/${id}/documents?name=f${i}.txt`, opts)));
  } finally {
    store.put = realPut;
  }
  assert.equal(arrived, N, 'all requests reached the insert together');
  assert.deepEqual(results.map((r) => r.status).sort(), [200, 200, 200, 200, 200, 202]);
  assert.equal(new Set(results.map((r) => r.json.documentId)).size, 1);
  assert.equal(readdirSync(join(kit.objectDir, `t-${t.orgKey}/${id}`)).length, 1, 'losers removed their files');
  const events = await kit.pool.query("SELECT count(*)::int AS n FROM platform.outbox WHERE org_key = $1 AND type = 'eurus.dataset.document.uploaded.v1'", [t.orgKey]);
  assert.equal(events.rows[0].n, 1);
});

test('uploading a failed document again retries it', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const token = await t.token(['DatasetAdmin']);
  const opts = { token, raw: Buffer.from('retry me'), type: 'text/plain' };
  const first = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=r.txt`, opts)).json;
  await kit.pool.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4)', [
    t.orgKey, 'eurus.ingestion.document.failed.v1', 'x', JSON.stringify({ datasetId: id, documentId: first.documentId, errorCode: 'EUR-ING-1004', step: 'embed' }),
  ]);
  await kit.outbox.pollAll();
  assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${first.documentId}`, { token })).json.status, 'failed');
  const again = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=r.txt`, opts);
  assert.equal(again.status, 202);
  assert.equal(again.json.documentId, first.documentId);
  assert.equal(again.json.status, 'indexing');
  assert.equal(again.json.errorCode, null);
  const events = await kit.pool.query("SELECT count(*)::int AS n FROM platform.outbox WHERE org_key = $1 AND type = 'eurus.dataset.document.uploaded.v1'", [t.orgKey]);
  assert.equal(events.rows[0].n, 2);
});

test('a cursor from one list is refused on another', async () => {
  const t = await kit.createTenant();
  for (const n of ['a', 'b', 'c']) await newDataset(t, n);
  const token = await t.token(['User']);
  const page = await kit.call('GET', '/api/v1/datasets?limit=1', { token });
  const conv = await kit.call('GET', `/api/v1/conversations?cursor=${page.json.page.nextCursor}`, { token });
  assert.equal(conv.status, 400);
});

test('a poison event is dead-lettered after its retries and does not block later events', async () => {
  const { MAX_ATTEMPTS } = await import('../../chassis/outbox');
  const BAD = 'Bad"Key';
  const purge = async () => {
    await kit.pool.query('DELETE FROM platform.inbox WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)', [BAD]);
    await kit.pool.query('DELETE FROM platform.outbox_failures WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)', [BAD]);
    await kit.pool.query('DELETE FROM platform.outbox WHERE org_key = $1', [BAD]);
  };
  await purge(); // leftovers from an interrupted run
  try {
    const t = await kit.createTenant();
    const id = await newDataset(t);
    const token = await t.token(['DatasetAdmin']);
    const doc = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=p.txt`, { token, raw: Buffer.from('p'), type: 'text/plain' })).json;
    const insert = (orgKey: string, type: string, data: object) =>
      kit.pool.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4)', [orgKey, type, 'x', JSON.stringify(data)]);
    await insert(BAD, 'eurus.ingestion.document.indexed.v1', { documentId: doc.documentId }); // invalid org key: always fails
    await insert(t.orgKey, 'eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: doc.documentId, chunkCount: 2, status: 'indexed' });
    for (let i = 0; i < MAX_ATTEMPTS + 2; i++) await kit.outbox.pollAll();
    assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).json.status, 'indexed');
    const f = await kit.pool.query(
      "SELECT attempts FROM platform.outbox_failures WHERE consumer = 'dataset' AND event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)",
      [BAD],
    );
    assert.deepEqual(f.rows.map((r) => r.attempts), [MAX_ATTEMPTS]);
    assert.equal(await kit.outbox.pollAll(), 0, 'nothing is retried any more');
  } finally {
    await purge();
  }
});
