import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { CONFIG, Config } from './config';
import { Db } from './db';
import { Outbox } from './outbox';
import { startApp } from '../testkit';

let kit: Awaited<ReturnType<typeof startApp>>;
const TYPE = 'eurus.test.race.v1';
const ORG = 'outboxtest';

before(async () => {
  kit = await startApp();
});
after(async () => {
  await kit.pool.query('DELETE FROM platform.inbox WHERE event_id IN (SELECT id FROM platform.outbox WHERE type = $1)', [TYPE]);
  await kit.pool.query('DELETE FROM platform.outbox WHERE type = $1', [TYPE]);
  await kit.close();
});

test('two workers racing for the same event handle it once', async () => {
  const db = kit.app.get(Db);
  const config = kit.app.get<Config>(CONFIG);
  await db.transaction(async (tx) => {
    const ob = new Outbox(db, config);
    for (let i = 0; i < 5; i++) await ob.publish(tx, { orgKey: ORG, type: TYPE, subject: `x/${i}`, data: { i } });
  });
  const seen: number[] = [];
  const worker = () => {
    const w = new Outbox(db, config);
    // The pause keeps both workers inside their pass at the same time, so they really do collide.
    w.consume('race-test', [TYPE], async (e) => {
      await new Promise((r) => setTimeout(r, 20));
      seen.push(e.data.i as number);
    });
    return w;
  };
  await Promise.all([worker().pollAll(), worker().pollAll()]);
  assert.deepEqual([...seen].sort(), [0, 1, 2, 3, 4], 'each event exactly once');
});

test('a consumer only receives the event types it asked for', async () => {
  const db = kit.app.get(Db);
  const config = kit.app.get<Config>(CONFIG);
  const w = new Outbox(db, config);
  let got = 0;
  w.consume('type-filter-test', ['eurus.test.never.v1'], async () => {
    got++;
  });
  await w.pollAll();
  assert.equal(got, 0);
});
