// Tests for the conversation module (step 4), against the real app and a real PostgreSQL.
//
// The tests play the orchestrator (step 9) through the internal routes: begin a turn, renew its lease, stop it,
// finalize it. Each test uses its own user, so tests never see each other's conversations. The rule each test proves
// (R1..R14, from the step 4 design) is named in its title.
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { startApp } from '../../testkit';
import { uuid7 } from '../../chassis/ids';

type Kit = Awaited<ReturnType<typeof startApp>>;
type Tenant = Awaited<ReturnType<Kit['createTenant']>>;

let kit: Kit;
let a: Tenant;
let b: Tenant;

before(async () => {
  kit = await startApp();
  a = await kit.createTenant();
  b = await kit.createTenant();
});
after(() => kit.close());

/** A new user of tenant `t` (a fixed subject, so the same user can come back with a fresh token). */
async function user(t: Tenant = a, roles = ['User']) {
  const sub = uuid7();
  return { sub, token: await t.token(roles, sub), again: () => t.token(roles, sub) };
}

/** The tenant schema, for the few tests that must change a time or a counter by hand. */
const schema = (t: Tenant = a) => `"t_${t.orgKey}"`;

/** Begins a turn as the orchestrator would. Returns the response and the ids it chose. */
async function begin(token: string, body: Record<string, unknown>) {
  return kit.call('POST', '/internal/v1/turns/begin', { token, body });
}

function askBody(conversationId: string | 'new', text = 'How do I set up two-step verification?', extra: Record<string, unknown> = {}) {
  return {
    clientRequestId: uuid7(),
    kind: 'ask',
    conversationId,
    ...(conversationId === 'new' ? { newConversation: { id: uuid7() } } : {}),
    turnId: uuid7(),
    userMessage: { id: uuid7(), text },
    assistantMessageId: uuid7(),
    ...extra,
  };
}

/** Asks a question in a new conversation and returns the begin result. */
async function newChat(token: string, text?: string) {
  const res = await begin(token, askBody('new', text));
  assert.equal(res.status, 201, JSON.stringify(res.json));
  return res.json;
}

function finalize(token: string, messageId: string, body: Record<string, unknown> = { status: 'completed', text: 'Open Security settings [1].' }) {
  return kit.call('PATCH', `/internal/v1/messages/${messageId}`, { token, body });
}

async function history(token: string, conversationId: string, query = '') {
  const res = await kit.call('GET', `/api/v1/conversations/${conversationId}/messages${query}`, { token });
  assert.equal(res.status, 200, JSON.stringify(res.json));
  return res.json.items as any[];
}

async function events(t: Tenant, type: string, conversationId: string) {
  const { rows } = await kit.pool.query(
    'SELECT data FROM platform.outbox WHERE org_key = $1 AND type = $2 AND subject = $3 ORDER BY created_at, id',
    [t.orgKey, `eurus.conversation.${type}`, `${t.orgKey}/conversation/${conversationId}`],
  );
  return rows.map((r) => r.data);
}

// ------------------------------------------------------------------ conversations

test('create, list, read and rename your own conversations', async () => {
  const u = await user();
  const created = await kit.call('POST', '/api/v1/conversations', { token: u.token, body: { title: 'Leave policy' } });
  assert.equal(created.status, 201);
  assert.equal(created.json.titleSource, 'user');
  const id = created.json.id;
  // The same id again (a retried create) returns the same conversation, not a second one.
  const again = await kit.call('POST', '/api/v1/conversations', { token: u.token, body: { id, title: 'Leave policy' } });
  assert.equal(again.status, 200);
  assert.equal(again.json.id, id);

  const list = await kit.call('GET', '/api/v1/conversations', { token: u.token });
  assert.deepEqual(list.json.items.map((c: any) => c.id), [id]);
  const renamed = await kit.call('PATCH', `/api/v1/conversations/${id}`, { token: u.token, body: { title: 'Annual leave' } });
  assert.equal(renamed.json.title, 'Annual leave');
  assert.deepEqual(await events(a, 'conversation.updated.v1', id), [{ conversationId: id, fields: ['title'] }]);
  assert.equal((await kit.call('PATCH', `/api/v1/conversations/${id}`, { token: u.token, body: { title: '' } })).status, 400);
  assert.equal((await kit.call('POST', '/api/v1/conversations', { token: u.token, body: { datasetIds: [uuid7()] } })).json.code, 'EUR-DS-4041');
});

test('R4: only the owner sees a conversation; another user or tenant gets 404 on every route, never 403', async () => {
  const owner = await user();
  const other = await user();
  const foreign = await user(b);
  const chat = await newChat(owner.token);
  const id = chat.conversationId;
  const msg = chat.assistantMessage.id;
  for (const intruder of [other, foreign]) {
    const t = intruder.token;
    assert.equal((await kit.call('GET', `/api/v1/conversations/${id}`, { token: t })).status, 404);
    assert.equal((await kit.call('GET', `/api/v1/conversations/${id}/messages`, { token: t })).status, 404);
    assert.equal((await kit.call('PATCH', `/api/v1/conversations/${id}`, { token: t, body: { title: 'x' } })).status, 404);
    assert.equal((await kit.call('DELETE', `/api/v1/conversations/${id}`, { token: t })).status, 404);
    assert.equal((await kit.call('POST', `/internal/v1/messages/${msg}/heartbeat`, { token: t })).status, 404);
    assert.equal((await kit.call('POST', `/internal/v1/messages/${msg}/request-cancel`, { token: t })).status, 404);
    assert.equal((await finalize(t, msg)).status, 404);
    assert.equal((await begin(t, askBody(id))).status, 404);
    assert.ok(!(await kit.call('GET', '/api/v1/conversations', { token: t })).json.items.some((c: any) => c.id === id));
  }
  // The remaining routes, after the owner has a completed answer and an edit-able question.
  await finalize(owner.token, msg);
  const user1 = chat.userMessage.id;
  for (const intruder of [other, foreign]) {
    const t = intruder.token;
    assert.equal((await kit.call('GET', `/api/v1/conversations/${id}/messages/${msg}`, { token: t })).status, 404);
    assert.equal((await kit.call('PATCH', `/api/v1/conversations/${id}/messages/${msg}`, { token: t, body: { selected: true } })).status, 404);
    assert.equal((await kit.call('GET', `/api/v1/conversations/${id}/turns/${chat.turnId}/versions`, { token: t })).status, 404);
    assert.equal((await kit.call('PUT', `/api/v1/feedback/messages/${msg}`, { token: t, body: { value: 'up' } })).status, 404);
    assert.equal((await kit.call('DELETE', `/api/v1/feedback/messages/${msg}`, { token: t })).status, 404);
    // Someone else's message as the target of a regenerate or an edit, even inside the intruder's own conversation.
    const mine = await newChat(t);
    await finalize(t, mine.assistantMessage.id);
    const regen = await begin(t, { clientRequestId: uuid7(), kind: 'regenerate', conversationId: mine.conversationId, assistantMessageId: uuid7(), targetMessageId: msg });
    assert.equal(regen.status, 404);
    const edit = await begin(t, { clientRequestId: uuid7(), kind: 'edit', conversationId: mine.conversationId, turnId: uuid7(), userMessage: { id: uuid7(), text: 'x' }, assistantMessageId: uuid7(), targetMessageId: user1 });
    assert.equal(edit.status, 404);
  }
  // Creating a conversation with someone else's id does not confirm that it exists.
  assert.equal((await kit.call('POST', '/api/v1/conversations', { token: other.token, body: { id } })).json.code, 'EUR-CHAT-4041');
  const reuse = askBody('new');
  (reuse.newConversation as { id: string }).id = id;
  assert.equal((await begin(other.token, reuse)).json.code, 'EUR-CHAT-4041');
  const own = askBody('new');
  (own.newConversation as { id: string }).id = id;
  assert.equal((await begin(owner.token, own)).status, 409, 'the owner is told the conversation already exists');
  // An unknown id gives the same answer, so a 404 reveals nothing.
  assert.equal((await kit.call('GET', `/api/v1/conversations/${uuid7()}`, { token: owner.token })).json.code, 'EUR-CHAT-4041');
  assert.equal((await kit.call('GET', `/api/v1/conversations/${id}`, { token: owner.token })).status, 200);
});

test('an Auditor cannot use conversations; settings are readable by every member', async () => {
  const auditor = await user(a, ['Auditor']);
  assert.equal((await kit.call('GET', '/api/v1/conversations', { token: auditor.token })).status, 403);
  assert.equal((await begin(auditor.token, askBody('new'))).status, 403);
  assert.equal((await kit.call('GET', '/api/v1/conversation-settings', { token: auditor.token })).status, 200);
});

// ------------------------------------------------------------------ the turn

test('begin stores the question and reserves the answer in one step; the conversation is created with it', async () => {
  const u = await user();
  const chat = await newChat(u.token, 'What is our travel policy for conferences abroad and who approves it?');
  assert.equal(chat.turnNo, 1);
  assert.equal(chat.userMessage.seq, 1);
  assert.equal(chat.assistantMessage.seq, 2);
  assert.equal(chat.assistantMessage.status, 'streaming');
  assert.equal(chat.sessionNumber, 1);
  assert.equal(chat.questionNumber, 1);
  const conv = (await kit.call('GET', `/api/v1/conversations/${chat.conversationId}`, { token: u.token })).json;
  assert.equal(conv.title, 'What is our travel policy for conferences abroad and who app', 'provisional title: the first 60 characters');
  assert.equal(conv.titleSource, 'auto');
  const items = await history(u.token, chat.conversationId);
  assert.deepEqual(items.map((m) => [m.role, m.status]), [['user', 'completed'], ['assistant', 'streaming']]);
});

test('R2: the same request twice is applied once; the same id with a different body gets 422', async () => {
  const u = await user();
  const body = askBody('new');
  const first = await begin(u.token, body);
  const second = await begin(u.token, body);
  assert.equal(first.status, 201);
  assert.equal(second.status, 200);
  assert.equal(second.json.replayed, true);
  assert.equal(second.json.assistantMessage.id, first.json.assistantMessage.id);
  assert.equal(second.json.conversationId, first.json.conversationId, 'a retried "new conversation" does not make a second one');
  const changed = await begin(u.token, { ...body, userMessage: { ...body.userMessage, text: 'something else' } });
  assert.equal(changed.status, 422);
  assert.equal(changed.json.code, 'EUR-API-0422');
  assert.equal((await kit.call('GET', '/api/v1/conversations', { token: u.token })).json.items.length, 1);
});

test('R2: ten identical requests at the same moment make one turn', async () => {
  const u = await user();
  const body = askBody('new');
  const results = await Promise.all(Array.from({ length: 10 }, () => begin(u.token, body)));
  assert.deepEqual(results.map((r) => r.status).sort(), [200, 200, 200, 200, 200, 200, 200, 200, 200, 201]);
  const { rows } = await kit.pool.query(`SELECT count(*)::int AS n FROM ${schema()}.turns WHERE id = $1`, [body.turnId]);
  assert.equal(rows[0].n, 1);
});

test('R9: one answer at a time; a second question while one is written gets 409 with the active turn', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const second = askBody(chat.conversationId, 'second question');
  const busy = await begin(u.token, second);
  assert.equal(busy.status, 409);
  assert.equal(busy.json.code, 'EUR-CHAT-4091');
  assert.equal(busy.json.activeTurnId, chat.turnId);
  // The refused request left nothing behind, so the very same request works once the answer is done.
  assert.equal((await finalize(u.token, chat.assistantMessage.id)).status, 200);
  const retry = await begin(u.token, second);
  assert.equal(retry.status, 201);
  assert.equal(retry.json.turnNo, 2);
  assert.deepEqual([retry.json.userMessage.seq, retry.json.assistantMessage.seq], [3, 4]);
  // The database rule is the backstop: a second answer row being written cannot exist at all.
  await assert.rejects(
    kit.pool.query(
      `INSERT INTO ${schema()}.messages (id, conversation_id, turn_id, seq, role, status, variant_index, lease_expires_at)
       VALUES ($1, $2, $3, 99, 'assistant', 'streaming', 2, now() + interval '1 minute')`,
      [uuid7(), chat.conversationId, retry.json.turnId],
    ),
    /messages_one_active/,
  );
});

test('R3: twenty questions in a row are numbered without gaps; twenty at once on one conversation let one through', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  await finalize(u.token, chat.assistantMessage.id);
  for (let i = 2; i <= 20; i++) {
    const r = await begin(u.token, askBody(chat.conversationId, `question ${i}`));
    assert.equal(r.json.turnNo, i);
    assert.equal(r.json.assistantMessage.seq, 2 * i);
    await finalize(u.token, r.json.assistantMessage.id);
  }
  const race = await Promise.all(Array.from({ length: 20 }, (_, i) => begin(u.token, askBody(chat.conversationId, `racing ${i}`))));
  assert.equal(race.filter((r) => r.status === 201).length, 1);
  assert.ok(race.filter((r) => r.status !== 201).every((r) => r.json.code === 'EUR-CHAT-4091'));
});

test('questions are checked: empty gives EUR-CHAT-4001, over the tenant limit EUR-CHAT-4002, and the limit is a tenant setting', async () => {
  const t = await kit.createTenant();
  const u = await user(t);
  const admin = await user(t, ['OrgAdmin']);
  assert.equal((await begin(u.token, askBody('new', '   '))).json.code, 'EUR-CHAT-4001');
  const long = 'x'.repeat(4001);
  assert.equal((await begin(u.token, askBody('new', long))).json.code, 'EUR-CHAT-4002');
  assert.equal((await kit.call('PUT', '/api/v1/conversation-settings', { token: admin.token, body: { maxUserMessageChars: 5000 } })).status, 200);
  assert.equal((await begin(u.token, askBody('new', long))).status, 201);
});

test('the shape of a turn request is checked, every problem at once', async () => {
  const u = await user();
  const res = await begin(u.token, { kind: 'regenerate', conversationId: 'new', turnId: uuid7(), extra: 1 });
  assert.equal(res.status, 400);
  const pointers = res.json.errors.map((e: any) => e.pointer).sort();
  for (const p of ['/assistantMessageId', '/clientRequestId', '/extra', '/newConversation', '/targetMessageId', '/turnId']) assert.ok(pointers.includes(p), p);
});

// ------------------------------------------------------------------ finalize, lease, cancel

test('R5: an answer is finalized once; a retried finalize is recognised, a different one refused', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const body = { status: 'completed', text: 'Open **Security settings** [1].', citations: [{ marker: 1, documentId: uuid7(), title: 'IT SOP 12.pdf', page: 3, snippet: 'Security settings' }], answerMeta: { modelClass: 'chat.standard', usage: { inputTokens: 900, outputTokens: 40 }, latencyMs: 2100 } };
  const done = await finalize(u.token, chat.assistantMessage.id, body);
  assert.equal(done.status, 200);
  assert.equal(done.json.status, 'completed');
  assert.equal(done.json.variant.selected, true);
  assert.equal(done.json.citations.length, 1);
  assert.equal(done.json.answerMeta, undefined, 'answer details are not shown to users');
  const again = await finalize(u.token, chat.assistantMessage.id, body);
  assert.equal(again.status, 200);
  assert.equal(again.json.replayed, true);
  const other = await finalize(u.token, chat.assistantMessage.id, { ...body, text: 'different' });
  assert.equal(other.status, 409);
  assert.equal(other.json.code, 'EUR-CHAT-4095');
  assert.equal((await history(u.token, chat.conversationId))[1].text, 'Open **Security settings** [1].');
  const [ev] = (await events(a, 'message.created.v1', chat.conversationId)).filter((e) => e.role === 'assistant');
  assert.deepEqual(ev.usage, { inputTokens: 900, outputTokens: 40 });
  assert.equal(JSON.stringify(ev).includes('Security'), false, 'R13: no content in events');
});

test('R8: answer details and citations accept only known fields', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const leak = await finalize(u.token, chat.assistantMessage.id, { status: 'completed', text: 'x', answerMeta: { prompt: 'You are a helpful assistant' } });
  assert.equal(leak.status, 400);
  assert.equal(leak.json.errors[0].pointer, '/answerMeta/prompt');
  const cite = await finalize(u.token, chat.assistantMessage.id, { status: 'completed', text: 'x', citations: [{ documentId: uuid7(), body: 'whole chunk' }] });
  assert.equal(cite.json.errors[0].pointer, '/citations/0/body');
  assert.equal((await finalize(u.token, chat.assistantMessage.id, { status: 'failed', text: '' })).json.errors[0].pointer, '/errorCode');
});

test('R10, R11: a crashed writer frees the conversation; the next request takes over, and the old writer can no longer write', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const msg = chat.assistantMessage.id;
  const beat = await kit.call('POST', `/internal/v1/messages/${msg}/heartbeat`, { token: u.token });
  assert.equal(beat.status, 200);
  assert.equal(beat.json.cancelRequested, false);
  await kit.pool.query(`UPDATE ${schema()}.messages SET lease_expires_at = now() - interval '1 second' WHERE id = $1`, [msg]);
  // The old writer's lease is gone even though nobody has taken over yet (R11): no heartbeat, no finalize.
  const lost = await kit.call('POST', `/internal/v1/messages/${msg}/heartbeat`, { token: u.token });
  assert.deepEqual([lost.status, lost.json.status, lost.json.code, lost.json.messageStatus], [409, 409, 'EUR-CHAT-4095', 'streaming']);
  assert.equal((await finalize(u.token, msg)).json.code, 'EUR-CHAT-4095');
  const next = await begin(u.token, askBody(chat.conversationId, 'are you there?'));
  assert.equal(next.status, 201, 'the takeover lets the new question through');
  const items = await history(u.token, chat.conversationId);
  const old = items.find((m) => m.id === msg);
  assert.equal(old.status, 'failed');
  assert.equal(old.finishReason, 'lease_expired');
  assert.equal(old.errorCode, 'EUR-CHAT-5040');
  assert.equal(items[0].status, 'completed', 'R1: the question is still there');
  const zombie = await finalize(u.token, msg);
  assert.deepEqual([zombie.json.code, zombie.json.messageStatus], ['EUR-CHAT-4095', 'failed'], 'the zombie cannot overwrite, and learns it was taken over');
});

test('the sweeper marks abandoned answers failed, so a reader does not see "being written" for ever', async () => {
  const { ConversationSweeper } = await import('./index');
  const u = await user();
  const chat = await newChat(u.token);
  await kit.pool.query(`UPDATE ${schema()}.messages SET lease_expires_at = now() - interval '1 second' WHERE id = $1`, [chat.assistantMessage.id]);
  const failed = await kit.app.get(ConversationSweeper).sweepLeases();
  assert.ok((failed ?? 0) >= 1);
  assert.equal((await history(u.token, chat.conversationId))[1].status, 'failed');
  const evs = (await events(a, 'message.created.v1', chat.conversationId)).filter((e) => e.role === 'assistant');
  assert.equal(evs[0].finishReason, 'lease_expired');
});

test('Stop: the flag is set, a NOTIFY is sent, the heartbeat repeats it, and the partial answer is kept but left out of context', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const msg = chat.assistantMessage.id;
  const listener = await kit.pool.connect();
  try {
    await listener.query('LISTEN eurus_turn_cancel');
    const heard = new Promise<any>((resolve) => listener.on('notification', (n) => {
      const p = JSON.parse(n.payload ?? '{}');
      if (p.messageId === msg) resolve(p);
    }));
    const stop = await kit.call('POST', `/internal/v1/messages/${msg}/request-cancel`, { token: u.token });
    assert.deepEqual(stop.json, { messageId: msg, status: 'streaming', cancelRequested: true });
    assert.deepEqual(await heard, { orgKey: a.orgKey, conversationId: chat.conversationId, messageId: msg });
  } finally {
    await listener.query('UNLISTEN *');
    listener.release();
  }
  assert.equal((await kit.call('POST', `/internal/v1/messages/${msg}/heartbeat`, { token: u.token })).json.cancelRequested, true);
  const done = await finalize(u.token, msg, { status: 'cancelled', text: 'To set up two-step' });
  assert.equal(done.json.status, 'cancelled');
  assert.equal(done.json.finishReason, 'cancelled');
  assert.equal(done.json.text, 'To set up two-step');
  const { rows } = await kit.pool.query(`SELECT exclude_from_context, selected FROM ${schema()}.messages WHERE id = $1`, [msg]);
  assert.deepEqual(rows[0], { exclude_from_context: true, selected: false });
  // Stop after the answer finished changes nothing.
  assert.deepEqual((await kit.call('POST', `/internal/v1/messages/${msg}/request-cancel`, { token: u.token })).json, { messageId: msg, status: 'cancelled', cancelRequested: true });
});

// ------------------------------------------------------------------ variants (retry and regenerate)

test('variants: retry after a failure, at most 3 answers, a failed one never hides a good one, and an earlier one can be re-selected', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const conv = chat.conversationId;
  const v1 = chat.assistantMessage.id;
  await finalize(u.token, v1, { status: 'failed', text: '', errorCode: 'EUR-API-0503' });
  const regen = (target: string) => begin(u.token, { clientRequestId: uuid7(), kind: 'regenerate', conversationId: conv, assistantMessageId: uuid7(), targetMessageId: target });

  const r2 = await regen(v1);
  assert.equal(r2.status, 201);
  assert.equal(r2.json.assistantMessage.variantIndex, 2);
  assert.equal(r2.json.turnId, chat.turnId, 'a retry joins the same turn');
  assert.equal(r2.json.userMessage, null);
  await finalize(u.token, r2.json.assistantMessage.id, { status: 'completed', text: 'second try' });
  const r3 = await regen(r2.json.assistantMessage.id);
  await finalize(u.token, r3.json.assistantMessage.id, { status: 'failed', text: '', errorCode: 'EUR-API-0504' });

  let items = await history(u.token, conv);
  assert.deepEqual(items.map((m) => m.text), ['How do I set up two-step verification?', 'second try'], 'a failed variant 3 leaves variant 2 shown (D-4p)');
  assert.deepEqual(items[1].variant, { index: 2, count: 3, selected: true });
  assert.equal((await history(u.token, conv, '?includeVariants=true')).length, 4);

  const r4 = await regen(r3.json.assistantMessage.id);
  assert.equal(r4.status, 409);
  assert.equal(r4.json.code, 'EUR-CHAT-4096');

  // Re-selecting works only for a completed answer.
  assert.equal((await kit.call('PATCH', `/api/v1/conversations/${conv}/messages/${v1}`, { token: u.token, body: { selected: true } })).json.code, 'EUR-CHAT-4093');
  const ask2 = await begin(u.token, askBody(conv, 'next question'));
  await finalize(u.token, ask2.json.assistantMessage.id);
  const late = await regen(r2.json.assistantMessage.id);
  assert.equal(late.json.code, 'EUR-CHAT-4093', 'only the latest question can be regenerated');
  items = await history(u.token, conv);
  assert.equal(items.length, 4);
});

test('a regenerated answer that completes becomes the one shown, and the earlier one steps back but stays stored', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const v1 = chat.assistantMessage.id;
  await finalize(u.token, v1, { status: 'completed', text: 'first answer' });
  const r2 = await begin(u.token, { clientRequestId: uuid7(), kind: 'regenerate', conversationId: chat.conversationId, assistantMessageId: uuid7(), targetMessageId: v1 });
  // While variant 2 is being written, variant 1 stays the one shown (D-4p).
  assert.deepEqual((await history(u.token, chat.conversationId)).map((m) => m.text), ['How do I set up two-step verification?', 'first answer']);
  await finalize(u.token, r2.json.assistantMessage.id, { status: 'completed', text: 'second answer' });
  assert.deepEqual((await history(u.token, chat.conversationId)).map((m) => m.text), ['How do I set up two-step verification?', 'second answer']);
  const { rows } = await kit.pool.query(`SELECT variant_index, selected, exclude_from_context FROM ${schema()}.messages WHERE turn_id = $1 AND role = 'assistant' ORDER BY variant_index`, [chat.turnId]);
  assert.deepEqual(rows, [{ variant_index: 1, selected: false, exclude_from_context: true }, { variant_index: 2, selected: true, exclude_from_context: false }]);
  // And back again: re-selecting variant 1.
  const back = await kit.call('PATCH', `/api/v1/conversations/${chat.conversationId}/messages/${v1}`, { token: u.token, body: { selected: true } });
  assert.equal(back.status, 200);
  assert.deepEqual((await history(u.token, chat.conversationId)).map((m) => m.text)[1], 'first answer');
});

// ------------------------------------------------------------------ edit, keeping the earlier version

test('R12, R14: an edit keeps the earlier question and answer, viewable as version 1 of 2, and only the newest is current', async () => {
  const u = await user();
  const chat = await newChat(u.token, 'How do I reset MFA?');
  const conv = chat.conversationId;
  await finalize(u.token, chat.assistantMessage.id, { status: 'completed', text: 'Use the portal.' });
  await kit.call('PUT', `/api/v1/feedback/messages/${chat.assistantMessage.id}`, { token: u.token, body: { value: 'down', reasonCode: 'incomplete' } });

  const edit = await begin(u.token, { clientRequestId: uuid7(), kind: 'edit', conversationId: conv, turnId: uuid7(), userMessage: { id: uuid7(), text: 'How do I reset MFA on my phone?' }, assistantMessageId: uuid7(), targetMessageId: chat.userMessage.id });
  assert.equal(edit.status, 201, JSON.stringify(edit.json));
  assert.equal(edit.json.versionNo, 2);
  await finalize(u.token, edit.json.assistantMessage.id, { status: 'completed', text: 'Open the app settings.' });

  const items = await history(u.token, conv);
  assert.deepEqual(items.map((m) => m.text), ['How do I reset MFA on my phone?', 'Open the app settings.']);
  assert.deepEqual(items[0].version, { no: 2, count: 2 });

  const versions = (await kit.call('GET', `/api/v1/conversations/${conv}/turns/${edit.json.turnId}/versions`, { token: u.token })).json.items;
  assert.equal(versions.length, 2);
  assert.deepEqual(versions.map((v: any) => [v.versionNo, v.current, v.question.text]), [[1, false, 'How do I reset MFA?'], [2, true, 'How do I reset MFA on my phone?']]);
  assert.equal(versions[0].answers[0].text, 'Use the portal.', 'the earlier answer is kept');
  assert.deepEqual(versions[0].answers[0].myFeedback, { value: 'down', reasonCode: 'incomplete', comment: null }, 'with its feedback');

  // The tree: the new version has the same parent as the one it replaced.
  const { rows } = await kit.pool.query(`SELECT id, parent_turn_id, edited_from_turn_id, superseded_at IS NOT NULL AS gone FROM ${schema()}.turns WHERE conversation_id = $1 ORDER BY turn_no`, [conv]);
  assert.deepEqual(rows.map((r) => [r.parent_turn_id, r.gone]), [[null, true], [null, false]]);
  assert.equal(rows[1].edited_from_turn_id, rows[0].id);
  const ctx = await kit.pool.query(`SELECT bool_and(exclude_from_context) AS out FROM ${schema()}.messages WHERE turn_id = $1`, [chat.turnId]);
  assert.equal(ctx.rows[0].out, true, 'the earlier version is left out of what the model sees');

  // Earlier versions are read-only.
  assert.equal((await kit.call('PUT', `/api/v1/feedback/messages/${chat.assistantMessage.id}`, { token: u.token, body: { value: 'up' } })).json.code, 'EUR-CHAT-4093');
  const regenOld = await begin(u.token, { clientRequestId: uuid7(), kind: 'regenerate', conversationId: conv, assistantMessageId: uuid7(), targetMessageId: chat.assistantMessage.id });
  assert.equal(regenOld.json.code, 'EUR-CHAT-4093');
  const editOld = await begin(u.token, { clientRequestId: uuid7(), kind: 'edit', conversationId: conv, turnId: uuid7(), userMessage: { id: uuid7(), text: 'x' }, assistantMessageId: uuid7(), targetMessageId: chat.userMessage.id });
  assert.equal(editOld.json.code, 'EUR-CHAT-4093');

  // A third version, then a follow-up question: the follow-up hangs under the newest version.
  const edit3 = await begin(u.token, { clientRequestId: uuid7(), kind: 'edit', conversationId: conv, turnId: uuid7(), userMessage: { id: uuid7(), text: 'Reset MFA on Android' }, assistantMessageId: uuid7(), targetMessageId: edit.json.userMessage.id });
  assert.equal(edit3.json.versionNo, 3);
  await finalize(u.token, edit3.json.assistantMessage.id);
  const follow = await begin(u.token, askBody(conv, 'and on iOS?'));
  const parent = await kit.pool.query(`SELECT parent_turn_id FROM ${schema()}.turns WHERE id = $1`, [follow.json.turnId]);
  assert.equal(parent.rows[0].parent_turn_id, edit3.json.turnId);
});

// ------------------------------------------------------------------ feedback

test('feedback: set, replace and withdraw; only on completed answers; the comment never reaches an event', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const msg = chat.assistantMessage.id;
  const early = await kit.call('PUT', `/api/v1/feedback/messages/${msg}`, { token: u.token, body: { value: 'up' } });
  assert.equal(early.json.code, 'EUR-CHAT-4093', 'not while the answer is being written');
  await finalize(u.token, msg);
  const first = await kit.call('PUT', `/api/v1/feedback/messages/${msg}`, { token: u.token, body: { value: 'down', reasonCode: 'outdated', comment: 'This is the 2023 policy' } });
  assert.equal(first.status, 200);
  const second = await kit.call('PUT', `/api/v1/feedback/messages/${msg}`, { token: u.token, body: { value: 'up' } });
  assert.deepEqual([second.json.value, second.json.reasonCode, second.json.comment], ['up', null, null]);
  assert.equal((await kit.call('PUT', `/api/v1/feedback/messages/${msg}`, { token: u.token, body: { value: 'down', reasonCode: 'boring' } })).status, 400);
  assert.equal((await kit.call('DELETE', `/api/v1/feedback/messages/${msg}`, { token: u.token })).status, 204);
  assert.equal((await kit.call('DELETE', `/api/v1/feedback/messages/${msg}`, { token: u.token })).status, 204, 'withdrawing twice is harmless');
  const evs = await events(a, 'feedback.submitted.v1', chat.conversationId);
  assert.deepEqual(evs.map((e) => [e.value, e.withdrawn]), [['down', false], ['up', false], [null, true]]);
  assert.equal(JSON.stringify(evs).includes('2023'), false, 'R13: the comment stays out of events');
  assert.deepEqual((await kit.call('GET', '/api/v1/feedback/reasons', { token: u.token })).json.items.length, 7);
});

// ------------------------------------------------------------------ delete, purge, retention, settings

test('R6: delete hides the conversation at once, stops an answer being written, and fixes the removal date', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const before = Date.now();
  const del = await kit.call('DELETE', `/api/v1/conversations/${chat.conversationId}`, { token: u.token });
  assert.equal(del.status, 200);
  const days = (Date.parse(del.json.purgeAt) - before) / 86_400_000;
  assert.ok(days > 29.9 && days < 30.1, `default window is 30 days (got ${days})`);
  assert.equal((await kit.call('GET', `/api/v1/conversations/${chat.conversationId}`, { token: u.token })).status, 404);
  assert.equal((await kit.call('DELETE', `/api/v1/conversations/${chat.conversationId}`, { token: u.token })).status, 404);
  const { rows } = await kit.pool.query(`SELECT cancel_requested_at IS NOT NULL AS stop FROM ${schema()}.messages WHERE id = $1`, [chat.assistantMessage.id]);
  assert.equal(rows[0].stop, true);
  assert.equal((await finalize(u.token, chat.assistantMessage.id)).status, 404, 'the writer learns the chat is gone and stops');
  assert.deepEqual(await events(a, 'conversation.deleted.v1', chat.conversationId), [{ conversationId: chat.conversationId, reason: 'user' }]);
});

test('delete windows: an admin picks 24 hours, 7, 30 or 90 days; a change applies only to later deletes', async () => {
  const t = await kit.createTenant();
  const u = await user(t);
  const admin = await user(t, ['Admin']);
  const put = (body: unknown, token = admin.token) => kit.call('PUT', '/api/v1/conversation-settings', { token, body });
  assert.equal((await put({ deleteWindow: '24h' }, u.token)).status, 403, 'only tenant admins change settings');
  assert.equal((await put({ deleteWindow: '14d' })).status, 400);
  assert.equal((await put({})).status, 400);
  assert.equal((await put({ deleteWindow: '24h' })).json.deleteWindow, '24h');

  const first = await newChat(u.token);
  const del1 = await kit.call('DELETE', `/api/v1/conversations/${first.conversationId}`, { token: u.token });
  const hours = (Date.parse(del1.json.purgeAt) - Date.now()) / 3_600_000;
  // The removal date is the DATABASE's now() + 24 h; its clock can run a little ahead of this process's, hence 24.01.
  assert.ok(hours > 23.9 && hours <= 24.01, `24-hour window (got ${hours})`);

  await put({ deleteWindow: '90d' });
  const { rows } = await kit.pool.query(`SELECT purge_at FROM ${schema(t)}.conversations WHERE id = $1`, [first.conversationId]);
  assert.equal(rows[0].purge_at.toISOString(), del1.json.purgeAt, 'already deleted conversations keep their date (D-4ac)');
  const second = await newChat(u.token);
  const del2 = await kit.call('DELETE', `/api/v1/conversations/${second.conversationId}`, { token: u.token });
  assert.ok((Date.parse(del2.json.purgeAt) - Date.now()) / 86_400_000 > 89.9);

  const evs = (await kit.pool.query("SELECT data FROM platform.outbox WHERE org_key = $1 AND type = 'eurus.conversation.settings.updated.v1' ORDER BY created_at", [t.orgKey])).rows;
  assert.deepEqual(evs.map((e) => e.data.deleteWindow), ['24h', '90d']);
});

test('purge removes deleted conversations whose date has come, with every version and answer; retention removes inactive ones', async () => {
  const { ConversationSweeper } = await import('./index');
  const t = await kit.createTenant();
  const u = await user(t);
  const due = await newChat(u.token);
  const notYet = await newChat(u.token);
  const stale = await newChat(u.token);
  const fresh = await newChat(u.token);
  for (const c of [due, notYet]) await kit.call('DELETE', `/api/v1/conversations/${c.conversationId}`, { token: u.token });
  await kit.pool.query(`UPDATE ${schema(t)}.conversations SET purge_at = now() - interval '1 second' WHERE id = $1`, [due.conversationId]);
  await kit.pool.query(`UPDATE ${schema(t)}.conversations SET purge_at = now() + interval '1 minute' WHERE id = $1`, [notYet.conversationId]);
  await kit.pool.query(`UPDATE ${schema(t)}.conversations SET last_activity_at = now() - interval '91 days' WHERE id = $1`, [stale.conversationId]);

  // A suspended organisation is still purged: the removal date the user was shown holds.
  await kit.pool.query("UPDATE platform.orgs SET status = 'suspended' WHERE org_key = $1", [t.orgKey]);
  const result = await kit.app.get(ConversationSweeper).purge();
  assert.ok(result);
  const left = (await kit.pool.query(`SELECT id FROM ${schema(t)}.conversations`)).rows.map((r) => r.id).sort();
  assert.deepEqual(left, [notYet.conversationId, fresh.conversationId].sort());
  const orphans = await kit.pool.query(`SELECT count(*)::int AS n FROM ${schema(t)}.messages WHERE conversation_id = ANY($1::uuid[])`, [[due.conversationId, stale.conversationId]]);
  assert.equal(orphans.rows[0].n, 0, 'turns and messages went with them');
  assert.deepEqual(await events(t, 'conversation.deleted.v1', stale.conversationId), [{ conversationId: stale.conversationId, reason: 'retention' }]);
});

test('turn limit: the 501st turn is refused with EUR-CHAT-4097', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  await finalize(u.token, chat.assistantMessage.id);
  await kit.pool.query(`UPDATE ${schema()}.conversations SET last_turn_no = 499 WHERE id = $1`, [chat.conversationId]);
  const last = await begin(u.token, askBody(chat.conversationId, 'the 500th'));
  assert.equal(last.status, 201, 'turn 500 is still allowed');
  assert.equal(last.json.turnNo, 500);
  await finalize(u.token, last.json.assistantMessage.id);
  const res = await begin(u.token, askBody(chat.conversationId, 'one more'));
  assert.equal(res.status, 409);
  assert.equal(res.json.code, 'EUR-CHAT-4097');
});

test('sessions: a question after 15 idle minutes starts a new session (ADR-355)', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  await finalize(u.token, chat.assistantMessage.id);
  const soon = await begin(u.token, askBody(chat.conversationId, 'soon after'));
  assert.deepEqual([soon.json.sessionNumber, soon.json.questionNumber], [1, 2]);
  await finalize(u.token, soon.json.assistantMessage.id);
  await kit.pool.query(`UPDATE ${schema()}.conversations SET last_user_message_at = now() - interval '16 minutes' WHERE id = $1`, [chat.conversationId]);
  const later = await begin(u.token, askBody(chat.conversationId, 'much later'));
  assert.deepEqual([later.json.sessionNumber, later.json.questionNumber], [2, 3]);
});

test('history pages through every message once, in either order', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  await finalize(u.token, chat.assistantMessage.id);
  for (let i = 2; i <= 3; i++) {
    const r = await begin(u.token, askBody(chat.conversationId, `q${i}`));
    await finalize(u.token, r.json.assistantMessage.id);
  }
  for (const order of ['asc', 'desc']) {
    const seen: number[] = [];
    let cursor: string | null = null;
    do {
      const res: any = await kit.call('GET', `/api/v1/conversations/${chat.conversationId}/messages?limit=4&order=${order}${cursor ? `&cursor=${cursor}` : ''}`, { token: u.token });
      seen.push(...res.json.items.map((m: any) => m.seq));
      cursor = res.json.page.nextCursor;
    } while (cursor);
    assert.deepEqual(seen, order === 'asc' ? [1, 2, 3, 4, 5, 6] : [6, 5, 4, 3, 2, 1]);
  }
  assert.equal((await kit.call('GET', `/api/v1/conversations/${chat.conversationId}/messages?order=sideways`, { token: u.token })).status, 400);
  assert.equal((await kit.call('GET', `/api/v1/conversations/${chat.conversationId}/messages?includeVariants=yes`, { token: u.token })).status, 400);
});

test('the list is ordered by last activity, and a late finalize never moves a conversation backwards', async () => {
  const u = await user();
  const older = await newChat(u.token);
  const newer = await newChat(u.token);
  let ids = (await kit.call('GET', '/api/v1/conversations', { token: u.token })).json.items.map((c: any) => c.id);
  assert.deepEqual(ids, [newer.conversationId, older.conversationId]);
  await finalize(u.token, older.assistantMessage.id);
  ids = (await kit.call('GET', '/api/v1/conversations', { token: u.token })).json.items.map((c: any) => c.id);
  assert.deepEqual(ids, [older.conversationId, newer.conversationId], 'the answer is activity');
  await kit.pool.query(`UPDATE ${schema()}.conversations SET last_activity_at = now() + interval '1 hour' WHERE id = $1`, [newer.conversationId]);
  await finalize(u.token, newer.assistantMessage.id);
  const { rows } = await kit.pool.query(`SELECT last_activity_at > now() + interval '59 minutes' AS kept FROM ${schema()}.conversations WHERE id = $1`, [newer.conversationId]);
  assert.equal(rows[0].kept, true);
});

// ------------------------------------------------------------------ fixes from the independent review

test('no deadlock or double selection when a user acts while an answer finishes (delete or select racing finalize)', async () => {
  const u = await user();
  for (let i = 0; i < 8; i++) {
    const chat = await newChat(u.token);
    const [del, fin] = await Promise.all([
      kit.call('DELETE', `/api/v1/conversations/${chat.conversationId}`, { token: u.token }),
      finalize(u.token, chat.assistantMessage.id),
    ]);
    assert.equal(del.status, 200);
    assert.ok([200, 404].includes(fin.status), `finalize racing a delete gives 200 or 404, got ${fin.status}`);
  }
  for (let i = 0; i < 8; i++) {
    const chat = await newChat(u.token);
    await finalize(u.token, chat.assistantMessage.id, { status: 'completed', text: 'v1' });
    const r2 = await begin(u.token, { clientRequestId: uuid7(), kind: 'regenerate', conversationId: chat.conversationId, assistantMessageId: uuid7(), targetMessageId: chat.assistantMessage.id });
    const [sel, fin] = await Promise.all([
      kit.call('PATCH', `/api/v1/conversations/${chat.conversationId}/messages/${chat.assistantMessage.id}`, { token: u.token, body: { selected: true } }),
      finalize(u.token, r2.json.assistantMessage.id, { status: 'completed', text: 'v2' }),
    ]);
    assert.deepEqual([sel.status, fin.status], [200, 200]);
    const { rows } = await kit.pool.query(`SELECT count(*)::int AS n FROM ${schema()}.messages WHERE turn_id = $1 AND selected`, [chat.turnId]);
    assert.equal(rows[0].n, 1, 'exactly one answer shown');
    assert.equal((await history(u.token, chat.conversationId)).length, 2);
  }
});

test('a retried request is replayed even after the question limit was lowered (R2 before validation)', async () => {
  const t = await kit.createTenant();
  const u = await user(t);
  const admin = await user(t, ['OrgAdmin']);
  const body = askBody('new', 'y'.repeat(3000));
  assert.equal((await begin(u.token, body)).status, 201);
  await kit.call('PUT', '/api/v1/conversation-settings', { token: admin.token, body: { maxUserMessageChars: 1000 } });
  const again = await begin(u.token, body);
  assert.equal(again.status, 200);
  assert.equal(again.json.replayed, true);
});

test('two admins saving different settings at the same time both keep their change', async () => {
  const t = await kit.createTenant();
  const one = await user(t, ['OrgAdmin']);
  const two = await user(t, ['Admin']);
  await Promise.all([
    kit.call('PUT', '/api/v1/conversation-settings', { token: one.token, body: { retentionDays: 45 } }),
    kit.call('PUT', '/api/v1/conversation-settings', { token: two.token, body: { maxUserMessageChars: 6000 } }),
  ]);
  const s = (await kit.call('GET', '/api/v1/conversation-settings', { token: one.token })).json;
  assert.deepEqual([s.retentionDays, s.maxUserMessageChars, s.deleteWindow], [45, 6000, '30d']);
});

test('finalize checks: a completed answer has text; answerStatus only on completed; no_answer defaults its status; counts are filled', async () => {
  const u = await user();
  const chat = await newChat(u.token);
  const msg = chat.assistantMessage.id;
  assert.equal((await finalize(u.token, msg, { status: 'completed', text: '' })).json.errors[0].pointer, '/text');
  assert.equal((await finalize(u.token, msg, { status: 'failed', errorCode: 'EUR-API-0503', answerStatus: 'answered' })).json.errors[0].pointer, '/answerStatus');
  assert.equal((await finalize(u.token, msg, { status: 'completed', text: 'x', finishReason: 7 })).json.errors[0].pointer, '/finishReason');
  const done = await finalize(u.token, msg, { status: 'completed', text: 'I could not find this in your documents.', finishReason: 'no_answer' });
  assert.deepEqual([done.json.answerStatus, done.json.variant.count, done.json.variant.selected], ['no_answer', 1, true]);
  const one = await kit.call('GET', `/api/v1/conversations/${chat.conversationId}/messages/${chat.userMessage.id}`, { token: u.token });
  assert.deepEqual(one.json.version, { no: 1, count: 1 });
});
