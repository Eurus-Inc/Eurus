// The outbox: how one module tells the others that something happened, without a half-done update.
//
// The problem it solves: if a service saves a document and then sends a message, a crash in between loses the
// message. Instead the service saves the document AND writes the message into the outbox table in ONE transaction.
// Both happen or neither does. Consumers then read the outbox and act on each event.
//
// Delivery is tracked per (consumer, event) in platform.outbox_deliveries, a small state machine
// (review item B1, decisions D-3h and D-3n):
//
//   pending --handler succeeded--> applied
//   pending --handler failed-----> pending again, after a back-off (4 s, 8 s, 16 s ... capped at 300 s)
//   pending --MAX_ATTEMPTS failures, or a PermanentError--> parked   (a human looks; `unpark` retries it)
//
//   - A consumer claims one delivery at a time with FOR UPDATE SKIP LOCKED, so several workers (this app on more than
//     one replica, and the Python worker from step 5) share the work instead of waiting on each other.
//   - The claim, the handler's own writes and "applied" commit in ONE transaction: the effect happens exactly once.
//   - A failure rolls all of that back, then a separate small transaction records the attempt, so the event comes back
//     later. The record is a compare-and-set on `attempts`, so two workers cannot count the same failure twice.
//   - Old events that every registered consumer has applied are deleted (retention), so the tables do not grow forever.
// The full protocol, which the Python worker must follow too, is written down in contracts/events/README.md.

import { Inject, Injectable, Logger, OnApplicationBootstrap, OnModuleDestroy } from '@nestjs/common';
import { CONFIG, Config } from './config';
import { Db, Tx } from './db';
import { uuid7 } from './ids';
import { isValidOrgKey } from './tenant-context';

export interface OutboxEvent {
  id: string;
  orgKey: string;
  /** Event type, for example eurus.dataset.document.uploaded.v1 */
  type: string;
  subject: string;
  data: Record<string, unknown>;
}

type Handler = (event: OutboxEvent, tx: Tx) => Promise<void>;
interface Consumer {
  name: string;
  types: string[];
  handler: Handler;
  registered: boolean;
}

/**
 * Throw this from a handler when retrying cannot help (an event that will never be valid, such as a malformed payload
 * or an invalid org key). The delivery is parked at once instead of being retried MAX_ATTEMPTS times (review B12).
 * Any other error counts as transient and is retried with back-off.
 */
export class PermanentError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'PermanentError';
  }
}

/**
 * The event names a tenant it cannot act on: an invalid org key, or a subject that does not start with `<orgKey>/`
 * (decision 0015, D-5i; MBD §5.9.1 `tenant_mismatch`). A bug or a forged row must never act on another tenant, so the
 * delivery is parked at once, before the handler runs. Its name is the reason stored in `last_error`.
 */
export class TenantMismatchError extends PermanentError {
  constructor(message: string) {
    super(message);
    this.name = 'tenant_mismatch';
  }
}

/** Throws TenantMismatchError unless the event's org key is valid and its subject starts with `<orgKey>/`. */
export function assertEventTenant(orgKey: string, subject: string): void {
  if (!isValidOrgKey(orgKey)) throw new TenantMismatchError('the org key is not valid');
  if (!subject.startsWith(`${orgKey}/`)) throw new TenantMismatchError('the subject does not start with the org key');
}

/** After this many failed attempts a delivery is parked. */
export const MAX_ATTEMPTS = 5;
/** Deliveries handled per consumer per pass. */
const BATCH = 50;
/** Retention job runs this often (it also needs the platform-job lock, so only one replica runs it). */
const RETENTION_EVERY_MS = 60 * 60_000;
/** Advisory-lock key for the retention job, so only one replica runs it at a time. */
const RETENTION_LOCK = 7340010;

/** Per-consumer counts for the readiness details and for operators (review B3). */
export interface Backlog {
  consumer: string;
  pending: number;
  parked: number;
  oldestPendingSeconds: number;
}

@Injectable()
export class Outbox implements OnApplicationBootstrap, OnModuleDestroy {
  private readonly log = new Logger('Outbox');
  private readonly consumers: Consumer[] = [];
  private timer?: NodeJS.Timeout;
  private retentionTimer?: NodeJS.Timeout;
  /** True while a pass is running, so two passes never overlap in this process. */
  private polling = false;

  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(CONFIG) private readonly config: Config,
  ) {}

  /**
   * Writes an event. Pass the caller's own transaction, so the event commits or rolls back with the change.
   * The subject must start with `<orgKey>/` (D-5i): consumers park anything else, so a wrong one is refused here, where
   * the bug is, instead of being found later as a parked delivery.
   */
  async publish(tx: Tx, e: { orgKey: string; type: string; subject: string; data: Record<string, unknown> }): Promise<string> {
    assertEventTenant(e.orgKey, e.subject);
    const id = uuid7();
    await tx.query('INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES ($1, $2, $3, $4, $5)', [
      id,
      e.orgKey,
      e.type,
      e.subject,
      JSON.stringify(e.data),
    ]);
    return id;
  }

  /** Registers a handler for some event types. `name` identifies the consumer in the delivery table. */
  consume(name: string, types: string[], handler: Handler): void {
    this.consumers.push({ name, types, handler, registered: false });
  }

  onApplicationBootstrap(): void {
    // Tests switch background timers off and call pollAll() / applyRetention() themselves, so they never wait for one.
    if (process.env.EURUS_CONTROL_BACKGROUND_DISABLED === '1') return;
    this.timer = setInterval(() => void this.pollAll(), this.config.outboxPollMs);
    this.timer.unref();
    this.retentionTimer = setInterval(() => void this.applyRetention().catch((e) => this.log.error(`retention failed: ${e.message}`)), RETENTION_EVERY_MS);
    this.retentionTimer.unref();
  }

  onModuleDestroy(): void {
    if (this.timer) clearInterval(this.timer);
    if (this.retentionTimer) clearInterval(this.retentionTimer);
  }

  /** One pass over every consumer. Returns how many events were applied. */
  async pollAll(): Promise<number> {
    if (this.polling) return 0;
    this.polling = true;
    let applied = 0;
    try {
      for (const c of this.consumers) applied += await this.pollOne(c);
    } catch (err) {
      this.log.error(`poll failed: ${(err as Error).message}`);
    } finally {
      this.polling = false;
    }
    return applied;
  }

  private async pollOne(c: Consumer): Promise<number> {
    if (!c.registered) {
      // Retention needs to know every consumer and the types it reads, including the Python worker's.
      await this.db.platformQuery(
        `INSERT INTO platform.outbox_consumers (name, types) VALUES ($1, $2)
         ON CONFLICT (name) DO UPDATE SET types = EXCLUDED.types, updated_at = now()`,
        [c.name, c.types],
      );
      c.registered = true;
    }
    // Enrol new events: one pending delivery row for every event of our types we have not seen yet. Retention keeps
    // the outbox small, so this anti-join stays cheap.
    await this.db.platformQuery(
      `INSERT INTO platform.outbox_deliveries (consumer, event_id, available_at)
       SELECT $1, o.id, o.created_at FROM platform.outbox o
        WHERE o.type = ANY($2)
          AND NOT EXISTS (SELECT 1 FROM platform.outbox_deliveries d WHERE d.consumer = $1 AND d.event_id = o.id)
       ON CONFLICT DO NOTHING`,
      [c.name, c.types],
    );
    let applied = 0;
    for (let i = 0; i < BATCH; i++) {
      const outcome = await this.handleNext(c);
      if (outcome === 'none') break;
      if (outcome === 'applied') applied++;
    }
    return applied;
  }

  /** Claims, handles and settles one delivery. */
  private async handleNext(c: Consumer): Promise<'none' | 'applied' | 'failed'> {
    let claimed: { event: OutboxEvent; attempts: number } | undefined;
    try {
      const done = await this.db.transaction(async (tx) => {
        const { rows } = await tx.query(
          `SELECT d.event_id, d.attempts, o.org_key, o.type, o.subject, o.data
             FROM platform.outbox_deliveries d JOIN platform.outbox o ON o.id = d.event_id
            WHERE d.consumer = $1 AND d.state = 'pending' AND d.available_at <= now()
            ORDER BY d.available_at, d.event_id
            LIMIT 1
            FOR UPDATE OF d SKIP LOCKED`,
          [c.name],
        );
        if (!rows.length) return false;
        const r = rows[0];
        claimed = { event: { id: r.event_id, orgKey: r.org_key, type: r.type, subject: r.subject, data: r.data }, attempts: r.attempts };
        // The tenant check comes before the handler, so no handler can forget it (D-5i).
        assertEventTenant(claimed.event.orgKey, claimed.event.subject);
        await c.handler(claimed.event, tx);
        await tx.query(
          "UPDATE platform.outbox_deliveries SET state = 'applied', applied_at = now(), last_error = NULL WHERE consumer = $1 AND event_id = $2",
          [c.name, r.event_id],
        );
        return true;
      });
      return done ? 'applied' : 'none';
    } catch (err) {
      if (!claimed) throw err; // the claim query itself failed: let pollAll log it
      // The transaction rolled back: the handler's writes are gone and the delivery is still pending.
      this.log.error(`${c.name} failed on ${claimed.event.type} ${claimed.event.id}: ${(err as Error).message}`);
      await this.recordFailure(c.name, claimed.event.id, claimed.attempts, err as Error).catch((e) =>
        this.log.error(`cannot record failure: ${(e as Error).message}`),
      );
      return 'failed';
    }
  }

  /** Counts a failed attempt: back off and retry later, or park (at the cap, or at once for a PermanentError). */
  private async recordFailure(consumer: string, eventId: string, attemptsSeen: number, error: Error): Promise<void> {
    const permanent = error instanceof PermanentError;
    const { rows } = await this.db.platformQuery<{ state: string; attempts: number }>(
      `UPDATE platform.outbox_deliveries
          SET attempts = attempts + 1,
              last_error = $4,
              available_at = now() + make_interval(secs => LEAST(300, 4 * power(2, LEAST(attempts, 8)))),
              state = CASE WHEN $5 OR attempts + 1 >= $6 THEN 'parked' ELSE 'pending' END
        WHERE consumer = $1 AND event_id = $2 AND state = 'pending' AND attempts = $3
        RETURNING state, attempts`,
      [consumer, eventId, attemptsSeen, `${error.name}: ${error.message}`.slice(0, 500), permanent, MAX_ATTEMPTS],
    );
    if (rows[0]?.state === 'parked') {
      this.log.error(`${consumer} parked event ${eventId} after ${rows[0].attempts} attempt(s): ${error.message} (see platform.outbox_deliveries)`);
    }
  }

  /** Pending and parked counts per consumer, and the age of the oldest pending delivery. */
  async backlog(): Promise<Backlog[]> {
    const { rows } = await this.db.platformQuery(
      `SELECT consumer,
              count(*) FILTER (WHERE state = 'pending')::int AS pending,
              count(*) FILTER (WHERE state = 'parked')::int AS parked,
              COALESCE(EXTRACT(EPOCH FROM now() - min(created_at) FILTER (WHERE state = 'pending')), 0)::float AS oldest
         FROM platform.outbox_deliveries WHERE state IN ('pending', 'parked')
        GROUP BY consumer ORDER BY consumer`,
    );
    return rows.map((r) => ({ consumer: r.consumer, pending: r.pending, parked: r.parked, oldestPendingSeconds: Math.round(r.oldest) }));
  }

  /**
   * Puts a parked delivery back in the queue with a fresh set of attempts (decision D-3n: an operator action, run with
   * `npm run outbox:unpark`, never an API). Returns false if there was no parked delivery with that id.
   */
  async unpark(consumer: string, eventId: string): Promise<boolean> {
    const { rowCount } = await this.db.platformQuery(
      `UPDATE platform.outbox_deliveries SET state = 'pending', attempts = 0, available_at = now()
        WHERE consumer = $1 AND event_id = $2 AND state = 'parked'`,
      [consumer, eventId],
    );
    return !!rowCount;
  }

  /**
   * Retention (review B2, D-3n): deletes events older than the retention period that EVERY registered consumer of
   * their type has applied, with their delivery rows. Parked or pending events are kept, whatever their age, until a
   * human deals with them. Runs on one replica at a time, in batches, so it never holds long locks.
   */
  async applyRetention(): Promise<number> {
    const ran = await this.db.withSessionLock(RETENTION_LOCK, async () => {
      let total = 0;
      for (;;) {
        const { rowCount } = await this.db.platformQuery(
          `WITH doomed AS (
             SELECT o.id FROM platform.outbox o
              WHERE o.created_at < now() - make_interval(days => $1)
                AND NOT EXISTS (
                  SELECT 1 FROM platform.outbox_consumers c
                   WHERE o.type = ANY(c.types)
                     AND NOT EXISTS (SELECT 1 FROM platform.outbox_deliveries d
                                      WHERE d.consumer = c.name AND d.event_id = o.id AND d.state = 'applied'))
              LIMIT 1000),
           gone AS (DELETE FROM platform.outbox_deliveries d USING doomed WHERE d.event_id = doomed.id)
           DELETE FROM platform.outbox o USING doomed WHERE o.id = doomed.id`,
          [this.config.outboxRetentionDays],
        );
        total += rowCount ?? 0;
        if (!rowCount) return total;
      }
    });
    return ran ?? 0;
  }
}
