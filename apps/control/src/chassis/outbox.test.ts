import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { CONFIG, Config } from './config';
import { Db } from './db';
import { Outbox } from './outbox';
import { startApp } from '../testkit';

let kit: Awaited<ReturnType<typeof startApp>>;
const TYPE = 'eurus.test.race.v1';
const T2 = 'eurus.test.delivery.v1';
const ORG = 'outboxtest';

before(async () => {
  kit = await startApp();
});
after(async () => {
  await kit.pool.query('DELETE FROM platform.outbox_deliveries WHERE event_id IN (SELECT id FROM platform.outbox WHERE type = ANY($1))', [[TYPE, T2]]);
  await kit.pool.query('DELETE FROM platform.outbox WHERE type = ANY($1)', [[TYPE, T2]]);
  await kit.pool.query("DELETE FROM platform.outbox_consumers WHERE name LIKE 'test-%'");
  await kit.close();
});

test('two workers racing for the same event handle it once', async () => {
  const db = kit.app.get(Db);
  const config = kit.app.get<Config>(CONFIG);
  await db.transaction(async (tx) => {
    const ob = new Outbox(db, config);
    for (let i = 0; i < 5; i++) await ob.publish(tx, { orgKey: ORG, type: TYPE, subject: `${ORG}/x/${i}`, data: { i } });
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

// ---- Stateful delivery (step 3 upgrade, decision D-3h) ----

/** Publishes one event of type T2 and returns its id. */
async function publishOne(data: Record<string, unknown> = {}): Promise<string> {
  const db = kit.app.get(Db);
  const config = kit.app.get<Config>(CONFIG);
  return db.transaction((tx) => new Outbox(db, config).publish(tx, { orgKey: ORG, type: T2, subject: `${ORG}/x`, data }));
}
const delivery = async (consumer: string, eventId: string) =>
  (await kit.pool.query('SELECT state, attempts, available_at > now() AS later, last_error FROM platform.outbox_deliveries WHERE consumer = $1 AND event_id = $2', [consumer, eventId])).rows[0];
/** Moves a delivery's retry time to now, as if the back-off had passed. */
const skipBackoff = (consumer: string, eventId: string) =>
  kit.pool.query('UPDATE platform.outbox_deliveries SET available_at = now() WHERE consumer = $1 AND event_id = $2', [consumer, eventId]);

test('a transient failure is retried after a back-off, not immediately, and parked after MAX_ATTEMPTS', async () => {
  const { MAX_ATTEMPTS } = await import('./outbox');
  const id = await publishOne();
  const w = new Outbox(kit.app.get(Db), kit.app.get<Config>(CONFIG));
  let calls = 0;
  w.consume('test-backoff', [T2], async (e) => {
    if (e.id === id) {
      calls++;
      throw new Error('dependency down');
    }
  });
  await w.pollAll();
  await w.pollAll(); // inside the back-off: not tried again
  assert.equal(calls, 1);
  const first = await delivery('test-backoff', id);
  assert.deepEqual([first.state, first.attempts, first.later], ['pending', 1, true]);
  for (let i = 1; i < MAX_ATTEMPTS; i++) {
    await skipBackoff('test-backoff', id);
    await w.pollAll();
  }
  assert.equal(calls, MAX_ATTEMPTS);
  const last = await delivery('test-backoff', id);
  assert.equal(last.state, 'parked');
  assert.match(last.last_error, /dependency down/);
  await skipBackoff('test-backoff', id);
  await w.pollAll();
  assert.equal(calls, MAX_ATTEMPTS, 'a parked delivery is never retried on its own');
});

test('a PermanentError parks at once; unpark gives it a fresh set of attempts', async () => {
  const { PermanentError } = await import('./outbox');
  const id = await publishOne();
  const w = new Outbox(kit.app.get(Db), kit.app.get<Config>(CONFIG));
  let fixed = false;
  w.consume('test-permanent', [T2], async (e) => {
    if (e.id === id && !fixed) throw new PermanentError('payload can never be valid');
  });
  await w.pollAll();
  assert.equal((await delivery('test-permanent', id)).state, 'parked');
  const backlog = (await w.backlog()).find((b) => b.consumer === 'test-permanent');
  assert.equal(backlog?.parked, 1);
  fixed = true; // a person fixed the cause
  assert.equal(await w.unpark('test-permanent', id), true);
  await w.pollAll();
  assert.equal((await delivery('test-permanent', id)).state, 'applied');
  assert.equal(await w.unpark('test-permanent', id), false, 'only parked deliveries can be unparked');
});

test('a failed handler leaves no trace of its writes: claim, effect and "applied" commit together', async () => {
  const id = await publishOne();
  const w = new Outbox(kit.app.get(Db), kit.app.get<Config>(CONFIG));
  await kit.pool.query('CREATE TABLE IF NOT EXISTS platform.test_effects (event_id uuid)');
  try {
    w.consume('test-atomic', [T2], async (e, tx) => {
      await tx.query('INSERT INTO platform.test_effects VALUES ($1)', [e.id]);
      if (e.id === id) throw new Error('fails after writing');
    });
    await w.pollAll();
    const effects = await kit.pool.query('SELECT count(*)::int AS n FROM platform.test_effects WHERE event_id = $1', [id]);
    assert.equal(effects.rows[0].n, 0, 'the write was rolled back with the failure');
    assert.equal((await delivery('test-atomic', id)).state, 'pending');
  } finally {
    await kit.pool.query('DROP TABLE platform.test_effects');
  }
});

test('retention deletes old events every registered consumer applied, and keeps the rest', async () => {
  const db = kit.app.get(Db);
  const config = kit.app.get<Config>(CONFIG);
  const done = await publishOne();
  const stuck = await publishOne();
  const fresh = await publishOne();
  const w = new Outbox(db, config);
  w.consume('test-retention', [T2], async (e) => {
    if (e.id === stuck) throw new (await import('./outbox')).PermanentError('parked on purpose');
  });
  await w.pollAll();
  // Age two of them past the retention period; `fresh` stays young.
  await kit.pool.query("UPDATE platform.outbox SET created_at = now() - interval '30 days' WHERE id = ANY($1)", [[done, stuck]]);
  // Other test consumers of T2 are registered too. Record all three events as applied by every one of them, except
  // that `stuck` stays parked for test-retention. Then only "parked" protects `stuck`, and only its age protects `fresh`.
  await kit.pool.query(
    `INSERT INTO platform.outbox_deliveries (consumer, event_id, state)
     SELECT c.name, e.id, 'applied' FROM platform.outbox_consumers c, unnest($1::uuid[]) AS e(id) WHERE $2 = ANY(c.types)
     ON CONFLICT (consumer, event_id) DO UPDATE SET state = 'applied'
       WHERE NOT (outbox_deliveries.consumer = 'test-retention' AND outbox_deliveries.event_id = $3)`,
    [[done, stuck, fresh], T2, stuck],
  );
  const parked = await kit.pool.query("SELECT state FROM platform.outbox_deliveries WHERE consumer = 'test-retention' AND event_id = $1", [stuck]);
  assert.equal(parked.rows[0].state, 'parked');
  await w.applyRetention();
  const left = await kit.pool.query('SELECT id FROM platform.outbox WHERE id = ANY($1)', [[done, stuck, fresh]]);
  assert.deepEqual(left.rows.map((r) => r.id).sort(), [fresh, stuck].sort(), 'the applied old event is gone; parked and young ones stay');
  const orphanDeliveries = await kit.pool.query('SELECT 1 FROM platform.outbox_deliveries WHERE event_id = $1', [done]);
  assert.equal(orphanDeliveries.rowCount, 0, 'its delivery rows went with it');
});

test('a background job runs on one replica at a time (session lock)', async () => {
  const db = kit.app.get(Db);
  let release!: () => void;
  let acquired!: () => void;
  const held = new Promise<void>((r) => (release = r));
  const inside = new Promise<void>((r) => (acquired = r));
  const first = db.withSessionLock(7340099, async () => {
    acquired();
    await held;
    return 'first';
  });
  await inside; // wait until the first caller really holds the lock (a fixed delay is flaky under load)
  assert.equal(await db.withSessionLock(7340099, async () => 'second'), undefined, 'the second caller skips the round');
  release();
  assert.equal(await first, 'first');
  assert.equal(await db.withSessionLock(7340099, async () => 'again'), 'again', 'free again afterwards');
});

test('publish refuses an event whose subject does not start with its org key (decision 0015, D-5i)', async () => {
  const db = kit.app.get(Db);
  const config = kit.app.get<Config>(CONFIG);
  const ob = new Outbox(db, config);
  for (const [orgKey, subject] of [[ORG, 'x'], [ORG, `other/${ORG}/x`], [ORG, `${ORG}x/1`], ['Bad Key', 'Bad Key/1']]) {
    await assert.rejects(
      db.transaction((tx) => ob.publish(tx, { orgKey, type: T2, subject, data: {} })),
      (e: Error) => e.name === 'tenant_mismatch',
      `${orgKey} ${subject}`,
    );
  }
});
