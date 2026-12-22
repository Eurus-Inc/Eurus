// The outbox: how one module tells the others that something happened, without a half-done update.
//
// The problem it solves: if a service saves a document and then sends a message, a crash in between loses the
// message. Instead the service saves the document AND writes the message into the outbox table in ONE transaction.
// Both happen or neither does. Consumers then read the outbox and act on each event.
//
// Rules this file keeps:
//   - A consumer handles each event once: claiming it (inbox row) and running the handler share one transaction.
//   - If a handler fails, the transaction rolls back and the event is tried again on the next pass.
//   - After MAX_ATTEMPTS failures the event is dead-lettered for that consumer, so one bad event cannot block the
//     events behind it.

import { Inject, Injectable, Logger, OnApplicationBootstrap, OnModuleDestroy } from '@nestjs/common';
import { CONFIG, Config } from './config';
import { Db, Tx } from './db';
import { uuid7 } from './ids';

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
}

/** After this many failures an event is dead-lettered for the consumer that failed on it. */
export const MAX_ATTEMPTS = 5;

@Injectable()
export class Outbox implements OnApplicationBootstrap, OnModuleDestroy {
  private readonly log = new Logger('Outbox');
  private readonly consumers: Consumer[] = [];
  private timer?: NodeJS.Timeout;
  /** True while a pass is running, so two passes never overlap in this process. */
  private polling = false;

  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(CONFIG) private readonly config: Config,
  ) {}

  /** Writes an event. Pass the caller's own transaction, so the event commits or rolls back with the change. */
  async publish(tx: Tx, e: { orgKey: string; type: string; subject: string; data: Record<string, unknown> }): Promise<string> {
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

  /** Registers a handler for some event types. `name` identifies the consumer in the inbox. */
  consume(name: string, types: string[], handler: Handler): void {
    this.consumers.push({ name, types, handler });
  }

  onApplicationBootstrap(): void {
    // Tests switch this off and call pollAll() themselves, so they never wait for a timer.
    if (process.env.EURUS_CONTROL_OUTBOX_DISABLED === '1') return;
    this.timer = setInterval(() => void this.pollAll(), this.config.outboxPollMs);
    this.timer.unref();
  }

  onModuleDestroy(): void {
    if (this.timer) clearInterval(this.timer);
  }

  /** One pass over every consumer. Returns how many events were handled. */
  async pollAll(): Promise<number> {
    if (this.polling) return 0;
    this.polling = true;
    let handled = 0;
    try {
      for (const c of this.consumers) handled += await this.pollOne(c);
    } catch (err) {
      this.log.error(`poll failed: ${(err as Error).message}`);
    } finally {
      this.polling = false;
    }
    return handled;
  }

  private async pollOne(c: Consumer): Promise<number> {
    // Oldest first, only events this consumer has not handled (or dead-lettered) yet.
    const { rows } = await this.db.platformQuery(
      `SELECT o.id, o.org_key, o.type, o.subject, o.data FROM platform.outbox o
        WHERE o.type = ANY($1)
          AND NOT EXISTS (SELECT 1 FROM platform.inbox i WHERE i.consumer = $2 AND i.event_id = o.id)
        ORDER BY o.created_at, o.id LIMIT 50`,
      [c.types, c.name],
    );
    let handled = 0;
    for (const r of rows) {
      try {
        await this.db.transaction(async (tx) => {
          const claimed = await tx.query('INSERT INTO platform.inbox (consumer, event_id) VALUES ($1, $2) ON CONFLICT DO NOTHING', [
            c.name,
            r.id,
          ]);
          if (!claimed.rowCount) return; // another worker got it first
          await c.handler({ id: r.id, orgKey: r.org_key, type: r.type, subject: r.subject, data: r.data }, tx);
          handled++;
        });
      } catch (err) {
        // The transaction rolled back, so the inbox row is gone and the event comes back on the next pass.
        this.log.error(`${c.name} failed on ${r.type} ${r.id}: ${(err as Error).message}`);
        await this.recordFailure(c.name, r.id, err as Error).catch((e) => this.log.error(`cannot record failure: ${e.message}`));
      }
    }
    return handled;
  }

  /** Counts a failed attempt; on the last allowed one, marks the event handled so it stops blocking the queue. */
  private async recordFailure(consumer: string, eventId: string, error: Error): Promise<void> {
    const { rows } = await this.db.platformQuery(
      `INSERT INTO platform.outbox_failures (consumer, event_id, last_error) VALUES ($1, $2, $3)
       ON CONFLICT (consumer, event_id)
       DO UPDATE SET attempts = platform.outbox_failures.attempts + 1, last_error = EXCLUDED.last_error, updated_at = now()
       RETURNING attempts`,
      [consumer, eventId, `${error.name}: ${error.message}`.slice(0, 500)],
    );
    if (rows[0].attempts >= MAX_ATTEMPTS) {
      await this.db.platformQuery('INSERT INTO platform.inbox (consumer, event_id) VALUES ($1, $2) ON CONFLICT DO NOTHING', [consumer, eventId]);
      this.log.error(`${consumer} gave up on event ${eventId} after ${MAX_ATTEMPTS} attempts (see platform.outbox_failures)`);
    }
  }
}
