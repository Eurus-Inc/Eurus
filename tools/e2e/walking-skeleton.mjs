#!/usr/bin/env node
// End to end, with the real processes: eurus-control (TypeScript), eurus-ai api and eurus-ai worker (Python),
// all talking through PostgreSQL and HTTP, as in production.
//
//   upload a document -> worker indexes it -> ask a question -> streamed, cited answer -> turn is stored
//
// Needs PostgreSQL (make deps-up) and a built control app (npm run build). Usage: node tools/e2e/walking-skeleton.mjs
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';
import pg from 'pg';
import { ensureKeys, ISSUER, mintToken } from '../dev-token.mjs';

const root = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const POSTGRES = process.env.EURUS_PLATFORM_POSTGRES_URL ?? 'postgresql://eurus:eurus@localhost:5432/eurus';
const CONTROL = 'http://127.0.0.1:18080';
const AI = 'http://127.0.0.1:18090';
const objectDir = mkdtempSync(join(tmpdir(), 'eurus-e2e-'));
const { publicKeyFile } = await ensureKeys();
const env = {
  ...process.env,
  EURUS_PLATFORM_POSTGRES_URL: POSTGRES,
  EURUS_PLATFORM_OIDC_ISSUER: ISSUER,
  EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE: publicKeyFile,
  EURUS_PLATFORM_OBJECT_DIR: objectDir,
  EURUS_CONTROL_PORT: '18080',
  EURUS_CONTROL_OUTBOX_POLL_MS: '200',
  EURUS_AI_CONTROL_URL: CONTROL,
  EURUS_AI_OUTBOX_POLL_MS: '200',
  EURUS_MODEL_GATEWAY_PROVIDER: 'local',
};

const procs = [];
function start(name, cmd, args, cwd) {
  const p = spawn(cmd, args, { cwd, env, stdio: ['ignore', 'pipe', 'pipe'] });
  let log = '';
  p.stdout.on('data', (d) => (log += d));
  p.stderr.on('data', (d) => (log += d));
  procs.push({ name, p, log: () => log });
  return p;
}
async function until(what, fn, ms = 30000) {
  const end = Date.now() + ms;
  for (;;) {
    try {
      const v = await fn();
      if (v) return v;
    } catch {}
    if (Date.now() > end) throw new Error(`timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 150));
  }
}
const api = async (base, method, path, { token, body, raw, type } = {}) => {
  const res = await fetch(base + path, {
    method,
    headers: { ...(token ? { authorization: `Bearer ${token}` } : {}), ...(raw ? { 'content-type': type } : body ? { 'content-type': 'application/json' } : {}) },
    body: raw ?? (body ? JSON.stringify(body) : undefined),
  });
  const text = await res.text();
  let json;
  try { json = JSON.parse(text); } catch {}
  return { status: res.status, json, text, res };
};

const orgKey = `e2e${Math.random().toString(36).slice(2, 8)}`;
const orgKey2 = `e2f${Math.random().toString(36).slice(2, 8)}`;
let failed = false;
const step = (n) => console.log(`  ok  ${n}`);

try {
  start('control', 'node', ['apps/control/dist/main.js'], root);
  start('ai-api', 'uv', ['run', 'uvicorn', 'eurus_ai.main:app', '--port', '18090', '--log-level', 'warning'], join(root, 'apps/ai'));
  start('ai-worker', 'uv', ['run', 'python', '-m', 'eurus_ai.worker'], join(root, 'apps/ai'));
  await until('control to be ready', async () => (await api(CONTROL, 'GET', '/healthz/ready')).status === 200);
  await until('ai api to be ready', async () => (await api(AI, 'GET', '/healthz/ready')).status === 200);
  step('three processes are up and ready');

  const platform = await mintToken({ tid: '_platform', roles: ['PlatformAdmin'] });
  const org = await api(CONTROL, 'POST', '/api/v1/orgs', { token: platform, body: { name: 'E2E Corp', orgKey } });
  assert.equal(org.status, 201, org.text);
  const org2 = await api(CONTROL, 'POST', '/api/v1/orgs', { token: platform, body: { name: 'Other Corp', orgKey: orgKey2 } });
  assert.equal(org2.status, 201, org2.text);
  const admin = await mintToken({ tid: orgKey, oid: org.json.orgId, roles: ['OrgAdmin'] });
  const alice = await mintToken({ tid: orgKey, oid: org.json.orgId, roles: ['User'], sub: crypto.randomUUID() });
  const outsider = await mintToken({ tid: orgKey2, oid: org2.json.orgId, roles: ['OrgAdmin'] });
  step('organizations created');

  const ds = await api(CONTROL, 'POST', '/api/v1/datasets', { token: admin, body: { name: 'HR handbook' } });
  assert.equal(ds.status, 201, ds.text);
  const handbook = `# Leave policy

## Annual leave

Full-time employees get 25 days of annual leave each year. Unused leave carries over for one year.

## Sick leave

Employees get 10 days of paid sick leave per year.

# Travel

## Flights

Flights over six hours may be booked in business class with manager approval.
`;
  const up = await api(CONTROL, 'POST', `/api/v1/datasets/${ds.json.datasetId}/documents?name=hr-handbook.md`, { token: admin, raw: handbook, type: 'text/markdown' });
  assert.equal(up.status, 202, up.text);
  assert.equal(up.json.status, 'indexing');
  step('document uploaded (202, indexing)');

  const indexed = await until('the document to be indexed', async () => {
    const d = await api(CONTROL, 'GET', `/api/v1/datasets/${ds.json.datasetId}/documents/${up.json.documentId}`, { token: admin });
    if (d.json?.status === 'failed') throw new Error(`indexing failed: ${d.json.errorCode}`);
    return d.json?.status === 'indexed' ? d.json : null;
  });
  assert.ok(indexed.chunkCount >= 3, `expected 3+ chunks, got ${indexed.chunkCount}`);
  step(`worker indexed it through the outbox (${indexed.chunkCount} chunks, status flowed back to the dataset)`);

  const conv = await api(CONTROL, 'POST', '/api/v1/conversations', { token: alice, body: { datasetIds: [ds.json.datasetId] } });
  assert.equal(conv.status, 201, conv.text);

  // Ask a question and watch the stream arrive.
  const started = Date.now();
  const res = await fetch(`${AI}/api/v1/chat/conversations/${conv.json.conversationId}/turns`, {
    method: 'POST',
    headers: { authorization: `Bearer ${alice}`, 'content-type': 'application/json' },
    body: JSON.stringify({ message: 'How many days of annual leave do I get?' }),
  });
  assert.equal(res.status, 200);
  assert.match(res.headers.get('content-type'), /text\/event-stream/);
  const events = [];
  let buf = '';
  const decoder = new TextDecoder();
  for await (const chunk of res.body) {
    buf += decoder.decode(chunk, { stream: true });
    let i;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      const f = Object.fromEntries(block.split('\n').filter((l) => /^(event|data|id):/.test(l)).map((l) => [l.slice(0, l.indexOf(':')), l.slice(l.indexOf(': ') + 2)]));
      if (f.event) events.push({ event: f.event, data: JSON.parse(f.data), at: Date.now() - started });
    }
  }
  const kinds = events.map((e) => e.event);
  assert.equal(kinds[0], 'turn.started');
  assert.equal(kinds.at(-1), 'turn.completed', JSON.stringify(events.at(-1)));
  const answer = events.filter((e) => e.event === 'delta').map((e) => e.data.text).join('');
  assert.match(answer, /25 days/);
  assert.match(answer, /\[1\]/);
  const cites = events.filter((e) => e.event === 'citation');
  // The offline test provider quotes its two best sentences, so there may be more than one citation.
  assert.ok(cites.length >= 1);
  assert.ok(cites.every((c) => c.data.title === 'hr-handbook.md'));
  assert.ok(cites.some((c) => /25 days/.test(c.data.snippet)), 'the 25-day source is cited');
  const t = events.at(-1).data.answerMeta.timings;
  step(`answer streamed with a citation: "${answer.trim()}"`);
  console.log(`        timings: retrieve ${t.retrieveMs} ms, first token ${t.firstTokenMs} ms, total ${t.totalMs} ms (local provider, no network)`);

  const msgs = await api(CONTROL, 'GET', `/api/v1/conversations/${conv.json.conversationId}/messages`, { token: alice });
  assert.deepEqual(msgs.json.items.map((m) => m.role), ['user', 'assistant']);
  assert.equal(msgs.json.items[1].content, answer);
  assert.equal(msgs.json.items[1].citations[0].documentId, up.json.documentId);
  assert.equal(msgs.json.items[1].citations.length, cites.length);
  assert.equal(msgs.json.items[1].messageId, events[0].data.messageId);
  step('the turn is stored in the conversation, with its citation');

  const miss = await api(AI, 'POST', `/api/v1/chat/conversations/${conv.json.conversationId}/turns`, { token: outsider, body: { message: 'hello' } });
  assert.equal(miss.status, 404);
  assert.equal((await api(CONTROL, 'GET', `/api/v1/conversations/${conv.json.conversationId}`, { token: outsider })).status, 404);
  assert.equal((await api(CONTROL, 'GET', `/api/v1/datasets/${ds.json.datasetId}`, { token: outsider })).status, 404);
  const search = await api(AI, 'POST', '/api/v1/search', { token: outsider, body: { query: 'annual leave', datasetIds: [ds.json.datasetId] } });
  assert.deepEqual(search.json, { items: [] });
  step('another tenant sees none of it (conversation, dataset, chat and search all 404 or empty)');

  const unanswerable = await api(AI, 'POST', `/api/v1/chat/conversations/${conv.json.conversationId}/turns`, { token: alice, body: { message: 'What is the capital of France?' } });
  assert.equal(unanswerable.status, 200);
  assert.doesNotMatch(unanswerable.text, /event: citation/);
  step('a question the document cannot answer produces no invented citation');
  console.log('\nWalking skeleton: PASSED');
} catch (err) {
  failed = true;
  console.error('\nWalking skeleton: FAILED\n', err);
  for (const { name, log } of procs) console.error(`\n--- ${name} log (tail) ---\n${log().split('\n').slice(-25).join('\n')}`);
} finally {
  for (const { p } of procs) p.kill('SIGTERM');
  await new Promise((r) => setTimeout(r, 500));
  const c = new pg.Client({ connectionString: POSTGRES });
  await c.connect();
  for (const k of [orgKey, orgKey2]) {
    await c.query(`DROP SCHEMA IF EXISTS "t_${k}" CASCADE`);
    await c.query('DELETE FROM platform.inbox WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = $1)', [k]);
    await c.query('DELETE FROM platform.outbox WHERE org_key = $1', [k]);
    await c.query('DELETE FROM platform.orgs WHERE org_key = $1', [k]);
  }
  await c.end();
  rmSync(objectDir, { recursive: true, force: true });
  process.exit(failed ? 1 : 0);
}
