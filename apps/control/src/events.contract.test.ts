// Events must match their published contracts (review item A4, decision D-3l).
//
// contracts/events/*.json describe every event's `data`. This test drives the real app through everything that
// publishes events (upload, retry, delete, the stuck-document sweeper, a late "indexed" for a deleted document) and
// validates every event it wrote against its schema. It also checks that the payloads our tests send AS ingestion are
// valid, so the consumer is tested with realistic input. Without this, "the contracts are the only coupling" would
// only be true on paper.
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { after, before, test } from 'node:test';
import Ajv2020 from 'ajv/dist/2020';
import { startApp } from './testkit';

const dir = join(__dirname, '../../../contracts/events');
const ajv = new Ajv2020({ allErrors: true, strict: true });
// The schemas use format "uuid"; ajv needs to be told what that means.
ajv.addFormat('uuid', /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i);
const validators = new Map<string, ReturnType<typeof ajv.compile>>();
for (const f of readdirSync(dir).filter((f) => f.startsWith('eurus.') && f.endsWith('.json'))) {
  validators.set(f.replace(/\.json$/, ''), ajv.compile(JSON.parse(readFileSync(join(dir, f), 'utf8'))));
}

const check = (type: string, data: unknown) => {
  const validate = validators.get(type);
  assert.ok(validate, `no contract for event type ${type}`);
  assert.ok(validate(data), `${type} does not match its contract: ${ajv.errorsText(validate.errors)}`);
};

let kit: Awaited<ReturnType<typeof startApp>>;
before(async () => {
  kit = await startApp();
});
after(() => kit.close());

test('every event the dataset module publishes matches its contract', async () => {
  const { DatasetSweeper } = await import('./modules/dataset');
  const t = await kit.createTenant();
  const token = await t.token(['DatasetAdmin']);
  const ds = (await kit.call('POST', '/api/v1/datasets', { token, body: { name: 'contracts' } })).json.datasetId;
  const up = (name: string, body: string) => kit.call('POST', `/api/v1/datasets/${ds}/documents?name=${name}`, { token, raw: Buffer.from(body), type: 'text/plain' });
  const ingestion = async (type: string, data: Record<string, unknown>) => {
    check(type, data); // what we pretend ingestion sends must itself be valid
    await kit.pool.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (gen_random_uuid(), $1, $2, $3, $4)', [t.orgKey, type, 'x', JSON.stringify(data)]);
  };

  const one = (await up('one.txt', 'one')).json;
  await ingestion('eurus.ingestion.document.failed.v1', { datasetId: ds, documentId: one.documentId, attempt: 1, errorCode: 'EUR-ING-1002', step: 'parse' });
  await kit.outbox.pollAll();
  await up('one.txt', 'one'); // retry -> attempt 2
  const two = (await up('two.txt', 'two')).json;
  await kit.pool.query(`UPDATE "t_${t.orgKey}".documents SET updated_at = now() - interval '2 hours' WHERE document_id = $1`, [two.documentId]);
  await kit.app.get(DatasetSweeper).sweepStuck(); // re-announce from the sweeper
  await kit.call('DELETE', `/api/v1/datasets/${ds}/documents/${two.documentId}`, { token });
  await ingestion('eurus.ingestion.document.indexed.v1', { datasetId: ds, documentId: two.documentId, attempt: 2, chunkCount: 1, status: 'indexed' });
  await kit.outbox.pollAll(); // late "indexed" for a deleted document -> deletion re-announced

  const { rows } = await kit.pool.query("SELECT type, data FROM platform.outbox WHERE org_key = $1 AND type LIKE 'eurus.dataset.%'", [t.orgKey]);
  const types = new Set(rows.map((r) => r.type));
  assert.ok(types.has('eurus.dataset.document.uploaded.v1') && types.has('eurus.dataset.document.deleted.v1'), 'both kinds were published');
  assert.ok(rows.length >= 6);
  for (const r of rows) check(r.type, r.data);
});

test('a payload that breaks a contract is caught (the check is not a no-op)', () => {
  const validate = validators.get('eurus.dataset.document.uploaded.v1')!;
  assert.equal(validate({ datasetId: 'x' }), false);
  assert.equal(validate({ datasetId: '01a29e9a-52d8-77a9-97f2-22e7ce50b25e', documentId: '01a29e9a-52d8-77a9-97f2-22e7ce50b25e', attempt: 0, contentVersion: 1, docType: 't', title: 't', objectKey: 'k' }), false, 'attempt starts at 1');
});
