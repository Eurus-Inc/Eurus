import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { startApp } from '../../testkit';

let kit: Awaited<ReturnType<typeof startApp>>;
let a: Awaited<ReturnType<typeof kit.createTenant>>;
let b: Awaited<ReturnType<typeof kit.createTenant>>;
let datasetId: string;
const ALICE = '0193a000-0000-7000-8000-00000000000a';
const BOB = '0193a000-0000-7000-8000-00000000000b';

before(async () => {
  kit = await startApp();
  a = await kit.createTenant();
  b = await kit.createTenant();
  const res = await kit.call('POST', '/api/v1/datasets', { token: await a.token(['DatasetAdmin']), body: { name: 'KB' } });
  datasetId = res.json.datasetId;
});
after(() => kit.close());

const create = async (t: typeof a, sub: string, ids: string[]) =>
  kit.call('POST', '/api/v1/conversations', { token: await t.token(['User'], sub), body: { datasetIds: ids } });

test('a conversation is created over existing datasets only', async () => {
  const ok = await create(a, ALICE, [datasetId]);
  assert.equal(ok.status, 201);
  assert.deepEqual(ok.json.datasetIds, [datasetId]);
  const missing = await create(a, ALICE, ['0193a000-0000-7000-8000-0000000000ff']);
  assert.equal(missing.status, 400);
  // a dataset from another tenant does not exist here
  const other = (await kit.call('POST', '/api/v1/datasets', { token: await b.token(['DatasetAdmin']), body: { name: 'B' } })).json.datasetId;
  assert.equal((await create(a, ALICE, [other])).status, 400);
  assert.equal((await kit.call('POST', '/api/v1/conversations', { token: await a.token(['User']), body: { datasetIds: [] } })).status, 400);
});

test('only the owner can read a conversation; others get 404', async () => {
  const conv = (await create(a, ALICE, [datasetId])).json.conversationId;
  assert.equal((await kit.call('GET', `/api/v1/conversations/${conv}`, { token: await a.token(['User'], ALICE) })).status, 200);
  assert.equal((await kit.call('GET', `/api/v1/conversations/${conv}`, { token: await a.token(['OrgAdmin'], BOB) })).status, 404);
  assert.equal((await kit.call('GET', `/api/v1/conversations/${conv}`, { token: await b.token(['User'], ALICE) })).status, 404);
  assert.equal((await kit.call('GET', `/api/v1/conversations/${conv}/messages`, { token: await a.token(['User'], BOB) })).status, 404);
  const mine = await kit.call('GET', '/api/v1/conversations', { token: await a.token(['User'], BOB) });
  assert.ok(!mine.json.items.some((c: any) => c.conversationId === conv));
});

test('the internal append stores turns in order and the owner reads them back', async () => {
  const conv = (await create(a, ALICE, [datasetId])).json.conversationId;
  const token = await a.token(['User'], ALICE);
  const citation = { index: 1, documentId: datasetId, datasetId, title: 'Leave policy', chunkId: datasetId, snippet: '25 days' };
  const turn = (q: string, ans: string, messageId?: string) =>
    kit.call('POST', `/internal/v1/conversations/${conv}/messages`, {
      token,
      body: { user: { content: q }, assistant: { content: ans, citations: [citation], answerMeta: { model: 'local' }, ...(messageId ? { messageId } : {}) } },
    });
  const first = await turn('How much leave?', 'You get 25 days [1].', '0193a000-0000-7000-8000-000000000111');
  assert.equal(first.status, 201);
  assert.equal(first.json.items[1].messageId, '0193a000-0000-7000-8000-000000000111');
  assert.equal((await turn('And sick leave?', 'Ten days [1].')).status, 201);

  const msgs = await kit.call('GET', `/api/v1/conversations/${conv}/messages`, { token });
  assert.deepEqual(msgs.json.items.map((m: any) => [m.seq, m.role]), [[1, 'user'], [2, 'assistant'], [3, 'user'], [4, 'assistant']]);
  assert.equal(msgs.json.items[1].citations[0].title, 'Leave policy');

  const page1 = await kit.call('GET', `/api/v1/conversations/${conv}/messages?limit=3`, { token });
  assert.equal(page1.json.items.length, 3);
  const page2 = await kit.call('GET', `/api/v1/conversations/${conv}/messages?limit=3&cursor=${page1.json.page.nextCursor}`, { token });
  assert.deepEqual(page2.json.items.map((m: any) => m.seq), [4]);
});

test('the internal append is refused for someone else\'s conversation and for bad bodies', async () => {
  const conv = (await create(a, ALICE, [datasetId])).json.conversationId;
  const body = { user: { content: 'q' }, assistant: { content: 'a' } };
  assert.equal((await kit.call('POST', `/internal/v1/conversations/${conv}/messages`, { token: await a.token(['User'], BOB), body })).status, 404);
  assert.equal((await kit.call('POST', `/internal/v1/conversations/${conv}/messages`, { token: await a.token(['User'], ALICE), body: { user: { content: 'q' } } })).status, 400);
});

test('storing a turn twice with the same assistant message id is a 409, not a 500', async () => {
  const conv = (await create(a, ALICE, [datasetId])).json.conversationId;
  const token = await a.token(['User'], ALICE);
  const body = { user: { content: 'q' }, assistant: { content: 'a', messageId: '0193a000-0000-7000-8000-000000000222' } };
  assert.equal((await kit.call('POST', `/internal/v1/conversations/${conv}/messages`, { token, body })).status, 201);
  const again = await kit.call('POST', `/internal/v1/conversations/${conv}/messages`, { token, body });
  assert.equal(again.status, 409);
  assert.equal(again.json.code, 'EUR-API-0409');
  const msgs = await kit.call('GET', `/api/v1/conversations/${conv}/messages`, { token });
  assert.equal(msgs.json.items.length, 2, 'the failed second attempt stored nothing');
});

test('concurrent turns never share sequence numbers', async () => {
  const conv = (await create(a, ALICE, [datasetId])).json.conversationId;
  const token = await a.token(['User'], ALICE);
  const turn = (i: number) =>
    kit.call('POST', `/internal/v1/conversations/${conv}/messages`, { token, body: { user: { content: `q${i}` }, assistant: { content: `a${i}` } } });
  const results = await Promise.all([1, 2, 3, 4, 5].map(turn));
  assert.ok(results.every((r) => r.status === 201));
  const msgs = await kit.call('GET', `/api/v1/conversations/${conv}/messages?limit=100`, { token });
  assert.deepEqual(msgs.json.items.map((m: any) => m.seq), [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  // each user message is directly followed by its own answer
  for (let i = 0; i < 10; i += 2) assert.equal(msgs.json.items[i].content.slice(1), msgs.json.items[i + 1].content.slice(1));
});
