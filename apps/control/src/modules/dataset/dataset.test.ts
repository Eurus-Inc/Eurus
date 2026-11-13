import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { readFileSync } from 'node:fs';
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
