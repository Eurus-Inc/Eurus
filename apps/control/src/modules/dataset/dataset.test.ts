import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { startApp } from '../../testkit';
import { Db } from '../../chassis/db';
import { ObjectStore } from '../../chassis/objectstore';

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
  assert.deepEqual(Object.keys(rows[0].data).sort(), ['attempt', 'contentVersion', 'datasetId', 'docType', 'documentId', 'objectKey', 'title']);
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
  await publish('eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: d1.documentId, attempt: 1, chunkCount: 3, status: 'indexed' });
  await publish('eurus.ingestion.document.failed.v1', { datasetId: id, documentId: d2.documentId, attempt: 1, errorCode: 'EUR-ING-1002', step: 'parse' });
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
    t.orgKey, 'eurus.ingestion.document.failed.v1', `${t.orgKey}/document/x`, JSON.stringify({ datasetId: id, documentId: first.documentId, attempt: 1, errorCode: 'EUR-ING-1004', step: 'embed' }),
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
  const id = await newDataset(t);
  const token = await t.token(['DatasetAdmin']);
  for (const n of ['a', 'b', 'c']) await kit.call('POST', `/api/v1/datasets/${id}/documents?name=${n}.txt`, { token, raw: Buffer.from(n), type: 'text/plain' });
  const page = await kit.call('GET', `/api/v1/datasets/${id}/documents?limit=1`, { token });
  assert.ok(page.json.page.nextCursor);
  const wrong = await kit.call('GET', `/api/v1/datasets?cursor=${page.json.page.nextCursor}`, { token });
  assert.equal(wrong.status, 400);
});

test('a poison event is parked at once and does not block later events', async () => {
  const BAD = 'Bad"Key';
  const purge = async () => {
    await kit.pool.query('DELETE FROM platform.outbox_deliveries WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)', [BAD]);
    await kit.pool.query('DELETE FROM platform.outbox WHERE org_key = $1', [BAD]);
  };
  await purge(); // leftovers from an interrupted run
  try {
    const t = await kit.createTenant();
    const id = await newDataset(t);
    const token = await t.token(['DatasetAdmin']);
    const doc = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=p.txt`, { token, raw: Buffer.from('p'), type: 'text/plain' })).json;
    const insert = (orgKey: string, type: string, data: object) =>
      kit.pool.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4)', [orgKey, type, `${orgKey}/document/x`, JSON.stringify(data)]);
    await insert(BAD, 'eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: doc.documentId, attempt: 1 }); // invalid org key: can never succeed
    // A valid tenant but a payload without `attempt`: it breaks the contract, so it is parked too and changes nothing.
    const noAttempt = await kit.pool.query(
      'INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4) RETURNING id',
      [t.orgKey, 'eurus.ingestion.document.failed.v1', `${t.orgKey}/document/x`, JSON.stringify({ datasetId: id, documentId: doc.documentId, errorCode: 'EUR-ING-1002', step: 'parse' })],
    );
    await kit.outbox.pollAll();
    const malformed = await kit.pool.query("SELECT state FROM platform.outbox_deliveries WHERE consumer = 'dataset' AND event_id = $1", [noAttempt.rows[0].id]);
    assert.equal(malformed.rows[0].state, 'parked', 'a payload without attempt is parked at once');
    assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).json.status, 'indexing', 'and did not fail the document');
    await insert(t.orgKey, 'eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: doc.documentId, attempt: 1, chunkCount: 2, status: 'indexed' });
    await kit.outbox.pollAll();
    assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).json.status, 'indexed');
    const f = await kit.pool.query(
      "SELECT state, attempts, last_error FROM platform.outbox_deliveries WHERE consumer = 'dataset' AND event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)",
      [BAD],
    );
    assert.equal(f.rows[0].state, 'parked', 'a permanent error parks at once, without five retries');
    assert.equal(f.rows[0].attempts, 1);
    // The chassis checks the tenant before any handler runs (decision 0015, D-5i), and says why it parked the event.
    assert.match(f.rows[0].last_error, /^tenant_mismatch: /);
  } finally {
    await purge();
  }
});

test('a file over the size limit is refused with 413', async () => {
  const id = await newDataset(a);
  const res = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=big.txt`, {
    token: await a.token(['DatasetAdmin']),
    raw: Buffer.alloc(6000, 'x'), // the test app allows 5000 bytes
    type: 'text/plain',
  });
  assert.equal(res.status, 413);
  assert.equal(res.json.code, 'EUR-API-0413');
});

test('an upload with no token is refused before the body is read', async () => {
  const id = await newDataset(a);
  // Over the size limit on purpose: if the body were read first, this would be a 413 instead of a 401.
  const res = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=x.txt`, { raw: Buffer.alloc(6000, 'x'), type: 'text/plain' });
  assert.equal(res.status, 401);
  assert.equal(res.json.code, 'EUR-API-0401');
});

test('a plain User cannot upload or delete', async () => {
  const id = await newDataset(a);
  const user = await a.token(['User']);
  assert.equal((await kit.call('POST', `/api/v1/datasets/${id}/documents?name=x.txt`, { token: user, raw: Buffer.from('x'), type: 'text/plain' })).status, 403);
  assert.equal((await kit.call('DELETE', `/api/v1/datasets/${id}`, { token: user })).status, 403);
});

test('deleting a document removes its row and file and queues a deleted event', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const token = await t.token(['DatasetAdmin']);
  const doc = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=gone.txt`, { token, raw: Buffer.from('bye'), type: 'text/plain' })).json;
  const file = join(kit.objectDir, `t-${t.orgKey}/${id}/${doc.documentId}`);
  assert.equal(readFileSync(file, 'utf8'), 'bye');
  assert.equal((await kit.call('DELETE', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).status, 204);
  assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).status, 404);
  assert.equal(existsSync(file), false);
  const ev = await kit.pool.query("SELECT data FROM platform.outbox WHERE org_key = $1 AND type = 'eurus.dataset.document.deleted.v1'", [t.orgKey]);
  assert.deepEqual(ev.rows.map((r) => r.data), [{ datasetId: id, documentId: doc.documentId }]);
  assert.equal((await kit.call('DELETE', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).status, 404, 'deleting twice is a 404');
});

test('a dataset with documents cannot be deleted (409); an empty one can', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const token = await t.token(['DatasetAdmin']);
  const doc = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=d.txt`, { token, raw: Buffer.from('d'), type: 'text/plain' })).json;
  const blocked = await kit.call('DELETE', `/api/v1/datasets/${id}`, { token });
  assert.equal(blocked.status, 409);
  assert.equal(blocked.json.code, 'EUR-API-0409');
  await kit.call('DELETE', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token });
  assert.equal((await kit.call('DELETE', `/api/v1/datasets/${id}`, { token })).status, 204);
  assert.equal((await kit.call('GET', `/api/v1/datasets/${id}`, { token })).status, 404);
});

test("another tenant cannot delete a dataset or a document (404) and nothing is lost", async () => {
  const id = await newDataset(a, 'Keep me');
  const ta = await a.token(['DatasetAdmin']);
  const doc = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=k.txt`, { token: ta, raw: Buffer.from('keep'), type: 'text/plain' })).json;
  const tb = await b.token(['OrgAdmin']);
  assert.equal((await kit.call('DELETE', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token: tb })).status, 404);
  assert.equal((await kit.call('DELETE', `/api/v1/datasets/${id}`, { token: tb })).status, 404);
  assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token: ta })).status, 200);
});

test('a failed upload transaction leaves no file behind', async () => {
  const { Outbox } = await import('../../chassis/outbox');
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const outbox = kit.app.get(Outbox);
  const realPublish = outbox.publish.bind(outbox);
  outbox.publish = async () => {
    throw new Error('outbox down');
  };
  let res;
  try {
    res = await kit.call('POST', `/api/v1/datasets/${id}/documents?name=f.txt`, { token: await t.token(['DatasetAdmin']), raw: Buffer.from('will roll back'), type: 'text/plain' });
  } finally {
    outbox.publish = realPublish;
  }
  assert.equal(res.status, 500);
  const dir = join(kit.objectDir, `t-${t.orgKey}/${id}`);
  assert.equal(existsSync(dir) ? readdirSync(dir).length : 0, 0, 'the stored file was removed');
  const rows = await kit.pool.query(`SELECT count(*)::int AS n FROM "t_${t.orgKey}".documents`);
  assert.equal(rows.rows[0].n, 0, 'no document row either');
});

test('on start-up an existing tenant that lacks a module\'s tables is brought up to date', async () => {
  const t = await kit.createTenant();
  // Pretend this tenant was created before the dataset module existed.
  await kit.pool.query(`DROP TABLE "t_${t.orgKey}".documents, "t_${t.orgKey}".datasets`);
  await kit.pool.query(`DELETE FROM "t_${t.orgKey}"._migrations WHERE module = 'dataset'`);
  const second = await startApp(); // a fresh start of the app
  try {
    const { rows } = await kit.pool.query('SELECT table_name FROM information_schema.tables WHERE table_schema = $1 ORDER BY 1', [`t_${t.orgKey}`]);
    assert.deepEqual(rows.map((r) => r.table_name), ['_migrations', 'conversation_settings', 'conversations', 'datasets', 'documents', 'message_feedback', 'messages', 'turn_requests', 'turns']);
  } finally {
    await second.close();
  }
});

test('a document is only reachable through its own dataset', async () => {
  const t = await kit.createTenant();
  const one = await newDataset(t, 'one');
  const two = await newDataset(t, 'two');
  const token = await t.token(['DatasetAdmin']);
  const doc = (await kit.call('POST', `/api/v1/datasets/${one}/documents?name=a.txt`, { token, raw: Buffer.from('a'), type: 'text/plain' })).json;
  assert.equal((await kit.call('GET', `/api/v1/datasets/${two}/documents/${doc.documentId}`, { token })).status, 404);
  assert.equal((await kit.call('DELETE', `/api/v1/datasets/${two}/documents/${doc.documentId}`, { token })).status, 404);
  assert.equal((await kit.call('GET', `/api/v1/datasets/${one}/documents/${doc.documentId}`, { token })).status, 200, 'still there');
});

test('an event whose org key tries to smuggle SQL is parked and changes nothing', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const token = await t.token(['DatasetAdmin']);
  const doc = (await kit.call('POST', `/api/v1/datasets/${id}/documents?name=s.txt`, { token, raw: Buffer.from('s'), type: 'text/plain' })).json;
  // If the key were pasted into SQL unchecked, this would point the update at the real tenant's schema.
  const evil = `x"; SET LOCAL search_path TO "t_${t.orgKey}`;
  try {
    await kit.pool.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4)', [
      evil, 'eurus.ingestion.document.indexed.v1', `${evil}/document/x`, JSON.stringify({ datasetId: id, documentId: doc.documentId, attempt: 1, chunkCount: 9, status: 'indexed' }),
    ]);
    await kit.outbox.pollAll();
    assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).json.status, 'indexing');
  } finally {
    await kit.pool.query('DELETE FROM platform.outbox_deliveries WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)', [evil]);
    await kit.pool.query('DELETE FROM platform.outbox WHERE org_key = $1', [evil]);
  }
});

// ---- Step 3 upgrade (decisions D-3a to D-3p) ----

const upload = async (t: typeof a, datasetId: string, name: string, body: Buffer | string, type = 'text/plain') =>
  kit.call('POST', `/api/v1/datasets/${datasetId}/documents?name=${encodeURIComponent(name)}`, {
    token: await t.token(['DatasetAdmin']),
    raw: Buffer.isBuffer(body) ? body : Buffer.from(body),
    type,
  });
const result = (orgKey: string, type: string, data: object) =>
  kit.pool.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4)', [orgKey, type, `${orgKey}/document/x`, JSON.stringify(data)]);

test('a delete whose file removal fails still answers 204: the document is gone (A1)', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const doc = (await upload(t, id, 'gone.txt', 'gone')).json;
  const store = kit.app.get(ObjectStore);
  const realRemove = store.remove.bind(store);
  store.remove = async () => {
    throw new Error('storage unavailable');
  };
  try {
    const res = await kit.call('DELETE', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token: await t.token(['DatasetAdmin']) });
    assert.equal(res.status, 204);
  } finally {
    store.remove = realRemove;
  }
  assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token: await t.token() })).status, 404);
});

test('a retry is a new attempt, and a late result from the old attempt is ignored (A2)', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const token = await t.token();
  const doc = (await upload(t, id, 'a2.txt', 'attempts')).json;
  await result(t.orgKey, 'eurus.ingestion.document.failed.v1', { datasetId: id, documentId: doc.documentId, attempt: 1, errorCode: 'EUR-ING-1004', step: 'embed' });
  await kit.outbox.pollAll();
  await upload(t, id, 'a2.txt', 'attempts'); // same bytes after a failure: retried as attempt 2
  const ev = await kit.pool.query(
    "SELECT data FROM platform.outbox WHERE org_key = $1 AND type = 'eurus.dataset.document.uploaded.v1' ORDER BY created_at DESC, id DESC LIMIT 1",
    [t.orgKey],
  );
  assert.equal(ev.rows[0].data.attempt, 2);
  // A late answer from attempt 1 arrives now: it must not change attempt 2's state.
  await result(t.orgKey, 'eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: doc.documentId, attempt: 1, chunkCount: 1, status: 'indexed' });
  await kit.outbox.pollAll();
  assert.equal((await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).json.status, 'indexing');
  await result(t.orgKey, 'eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: doc.documentId, attempt: 2, chunkCount: 4, status: 'indexed' });
  await kit.outbox.pollAll();
  const now = (await kit.call('GET', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token })).json;
  assert.equal(now.status, 'indexed');
  assert.equal(now.chunkCount, 4);
});

test('if the commit reply is lost but the row exists, the upload does not delete its file (A3)', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const db = kit.app.get(Db);
  const real = db.withTenant.bind(db);
  let first = true;
  db.withTenant = (async (ctx: any, fn: any) => {
    const out = await real(ctx, fn);
    if (first) {
      first = false;
      throw new Error('connection lost after COMMIT'); // the commit happened, but the caller never heard
    }
    return out;
  }) as typeof db.withTenant;
  let res;
  try {
    res = await upload(t, id, 'kept.txt', 'kept bytes');
  } finally {
    db.withTenant = real;
  }
  assert.equal(res.status, 500);
  const row = await kit.pool.query(`SELECT object_key FROM "t_${t.orgKey}".documents`);
  assert.equal(row.rowCount, 1, 'the row was committed');
  assert.ok(existsSync(join(kit.objectDir, row.rows[0].object_key)), 'and its file was kept');
});

test('content must match its declared type, and the name is cleaned (A5)', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const notPdf = await upload(t, id, 'fake.pdf', 'this is text', 'application/pdf');
  assert.equal(notPdf.status, 415);
  assert.equal(notPdf.json.code, 'EUR-DS-4152');
  const binary = await upload(t, id, 'bin.txt', Buffer.from([0x68, 0x00, 0x69]));
  assert.equal(binary.json.code, 'EUR-DS-4152');
  const wrongExt = await upload(t, id, 'report.pdf', 'plain text');
  assert.equal(wrongExt.status, 415);
  assert.equal(wrongExt.json.code, 'EUR-DS-4151');
  const pdf = await upload(t, id, 'real.pdf', Buffer.from('%PDF-1.7\nrest'), 'application/pdf');
  assert.equal(pdf.status, 202);
  const messy = await upload(t, id, '../../etc/\u0007pass\nwd.txt', 'clean me');
  assert.equal(messy.status, 202);
  assert.equal(messy.json.title, '.. .. etc pass wd.txt');
});

test('an "indexed" answer for a document deleted meanwhile re-announces the deletion (B6)', async () => {
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const doc = (await upload(t, id, 'race.txt', 'race')).json;
  await kit.call('DELETE', `/api/v1/datasets/${id}/documents/${doc.documentId}`, { token: await t.token(['DatasetAdmin']) });
  await result(t.orgKey, 'eurus.ingestion.document.indexed.v1', { datasetId: id, documentId: doc.documentId, attempt: 1, chunkCount: 2, status: 'indexed' });
  await kit.outbox.pollAll();
  const deleted = await kit.pool.query(
    "SELECT count(*)::int AS n FROM platform.outbox WHERE org_key = $1 AND type = 'eurus.dataset.document.deleted.v1' AND data->>'documentId' = $2",
    [t.orgKey, doc.documentId],
  );
  assert.equal(deleted.rows[0].n, 2, 'the original deletion plus one re-announcement');
});

test('a document stuck in indexing is retried as a new attempt, then failed after the last one (B5)', async () => {
  const { DatasetSweeper } = await import('./dataset.sweeper');
  const sweeper = kit.app.get(DatasetSweeper);
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const doc = (await upload(t, id, 'stuck.txt', 'stuck')).json;
  const age = () => kit.pool.query(`UPDATE "t_${t.orgKey}".documents SET updated_at = now() - interval '31 minutes' WHERE document_id = $1`, [doc.documentId]);
  const state = async () => (await kit.pool.query(`SELECT status, attempt, error_code FROM "t_${t.orgKey}".documents WHERE document_id = $1`, [doc.documentId])).rows[0];
  await sweeper.sweepStuck(); // not old yet: untouched
  assert.equal((await state()).attempt, 1);
  await age();
  await sweeper.sweepStuck();
  assert.deepEqual(await state(), { status: 'indexing', attempt: 2, error_code: null });
  const ev = await kit.pool.query(
    "SELECT data FROM platform.outbox WHERE org_key = $1 AND type = 'eurus.dataset.document.uploaded.v1' ORDER BY created_at DESC, id DESC LIMIT 1",
    [t.orgKey],
  );
  assert.equal(ev.rows[0].data.attempt, 2, 'announced again as attempt 2');
  await age();
  await sweeper.sweepStuck(); // attempt 3
  await age();
  await sweeper.sweepStuck(); // out of attempts
  assert.deepEqual(await state(), { status: 'failed', attempt: 3, error_code: 'EUR-DS-4081' });
});

test('orphan files older than an hour are removed; referenced and young files stay (B11)', async () => {
  const { DatasetSweeper, ORPHAN_MIN_AGE_MS } = await import('./dataset.sweeper');
  const sweeper = kit.app.get(DatasetSweeper);
  const store = kit.app.get(ObjectStore);
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const doc = (await upload(t, id, 'keep.txt', 'keep')).json;
  const orphan = `t-${t.orgKey}/${id}/orphan-file`;
  await store.put(orphan, Buffer.from('nobody points here'));
  await sweeper.sweepOrphans(Date.now()); // too young
  assert.equal(await store.exists(orphan), true);
  await sweeper.sweepOrphans(Date.now() + ORPHAN_MIN_AGE_MS + 1000);
  assert.equal(await store.exists(orphan), false, 'the orphan is gone');
  const row = await kit.pool.query(`SELECT object_key FROM "t_${t.orgKey}".documents WHERE document_id = $1`, [doc.documentId]);
  assert.equal(await store.exists(row.rows[0].object_key), true, 'a file a document points at is never removed');
});

test('a broken tenant does not stop the sweepers for the others', async () => {
  const { DatasetSweeper, ORPHAN_MIN_AGE_MS } = await import('./dataset.sweeper');
  const sweeper = kit.app.get(DatasetSweeper);
  const store = kit.app.get(ObjectStore);
  // A tenant that is still listed as active but whose schema is gone (what a removal in progress looks like).
  const broken = await kit.createTenant();
  await kit.pool.query(`DROP SCHEMA "t_${broken.orgKey}" CASCADE`);
  const brokenFile = `t-${broken.orgKey}/x/left-behind`;
  await store.put(brokenFile, Buffer.from('unknown'));
  // A healthy tenant with a stuck document and an orphan file.
  const t = await kit.createTenant();
  const id = await newDataset(t);
  const doc = (await upload(t, id, 'stuck.txt', 'stuck')).json;
  await kit.pool.query(`UPDATE "t_${t.orgKey}".documents SET updated_at = now() - interval '31 minutes' WHERE document_id = $1`, [doc.documentId]);
  const orphan = `t-${t.orgKey}/${id}/orphan-file`;
  await store.put(orphan, Buffer.from('nobody points here'));

  await sweeper.sweepStuck();
  const row = await kit.pool.query(`SELECT attempt FROM "t_${t.orgKey}".documents WHERE document_id = $1`, [doc.documentId]);
  assert.equal(row.rows[0].attempt, 2, 'the healthy tenant was still swept');
  await sweeper.sweepOrphans(Date.now() + ORPHAN_MIN_AGE_MS + 1000);
  assert.equal(await store.exists(orphan), false, 'the healthy tenant\'s orphan is removed');
  assert.equal(await store.exists(brokenFile), true, 'files of a tenant we cannot read are kept');
  await store.remove(brokenFile);
});

test('per-tenant limits are enforced at upload, with a clear answer (B9)', async () => {
  process.env.EURUS_CONTROL_TENANT_MAX_DOCUMENTS = '2';
  const small = await startApp();
  delete process.env.EURUS_CONTROL_TENANT_MAX_DOCUMENTS;
  try {
    const t = await small.createTenant();
    const token = await t.token(['DatasetAdmin']);
    const ds = (await small.call('POST', '/api/v1/datasets', { token, body: { name: 'limits' } })).json.datasetId;
    const up = (body: string) => small.call('POST', `/api/v1/datasets/${ds}/documents?name=l.txt`, { token, raw: Buffer.from(body), type: 'text/plain' });
    assert.equal((await up('one')).status, 202);
    assert.equal((await up('two')).status, 202);
    const third = await up('three');
    assert.equal(third.status, 409);
    assert.equal(third.json.code, 'EUR-DS-4091');
    assert.match(third.json.detail, /limit of 2 documents/);
    assert.equal((await up('one')).status, 200, 'the same bytes again are not a new document, so not refused');
  } finally {
    await small.close();
  }
});
