import { Inject, Injectable, Logger, OnApplicationBootstrap, OnModuleDestroy } from '@nestjs/common';
import { CONFIG, Config } from './config';
import { Db, Tx } from './db';
import { uuid7 } from './ids';

export interface OutboxEvent {
  id: string;
  orgKey: string;
  type: string;
  subject: string;
  data: Record<string, unknown>;
}

type Handler = (event: OutboxEvent, tx: Tx) => Promise<void>;

/** After this many failures an event is marked dead for the consumer, so it cannot starve the events behind it. */
export const MAX_ATTEMPTS = 5;

/**
 * Transactional outbox. publish() writes the event in the caller's transaction, so a state change and its event
 * commit together. Consumers poll; each (consumer, event) pair is processed once because the inbox insert and the
 * handler run in one transaction.
 */
@Injectable()
export class Outbox implements OnApplicationBootstrap, OnModuleDestroy {
  private readonly log = new Logger('Outbox');
  private readonly consumers: { name: string; types: string[]; handler: Handler }[] = [];
  private timer?: NodeJS.Timeout;
  private polling = false;

  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(CONFIG) private readonly config: Config,
  ) {}

  async publish(tx: Tx, e: { orgKey: string; type: string; subject: string; data: Record<string, unknown> }): Promise<string> {
    const id = uuid7();
    await tx.query(
      'INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES ($1, $2, $3, $4, $5)',
      [id, e.orgKey, e.type, e.subject, JSON.stringify(e.data)],
    );
    return id;
  }

  consume(name: string, types: string[], handler: Handler): void {
    this.consumers.push({ name, types, handler });
  }

  onApplicationBootstrap(): void {
    if (process.env.EURUS_CONTROL_OUTBOX_DISABLED === '1') return;
    this.timer = setInterval(() => void this.pollAll(), this.config.outboxPollMs);
    this.timer.unref();
  }

  onModuleDestroy(): void {
    if (this.timer) clearInterval(this.timer);
  }

  /** One polling pass over all consumers. Exposed so tests can drive it without waiting. */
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

  private async recordFailure(consumer: string, eventId: string, error: Error): Promise<void> {
    const { rows } = await this.db.pool.query(
      `INSERT INTO platform.outbox_failures (consumer, event_id, last_error) VALUES ($1, $2, $3)
       ON CONFLICT (consumer, event_id)
       DO UPDATE SET attempts = platform.outbox_failures.attempts + 1, last_error = EXCLUDED.last_error, updated_at = now()
       RETURNING attempts`,
      [consumer, eventId, `${error.name}: ${error.message}`.slice(0, 500)],
    );
    if (rows[0].attempts >= MAX_ATTEMPTS) {
      await this.db.pool.query('INSERT INTO platform.inbox (consumer, event_id) VALUES ($1, $2) ON CONFLICT DO NOTHING', [consumer, eventId]);
      this.log.error(`${consumer} gave up on event ${eventId} after ${MAX_ATTEMPTS} attempts (see platform.outbox_failures)`);
    }
  }

  private async pollOne(c: { name: string; types: string[]; handler: Handler }): Promise<number> {
    const { rows } = await this.db.pool.query(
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
          const claimed = await tx.query(
            'INSERT INTO platform.inbox (consumer, event_id) VALUES ($1, $2) ON CONFLICT DO NOTHING',
            [c.name, r.id],
          );
          if (!claimed.rowCount) return; // another worker already handled it
          await c.handler({ id: r.id, orgKey: r.org_key, type: r.type, subject: r.subject, data: r.data }, tx);
          handled++;
        });
      } catch (err) {
        // Rolled back, so the event is retried on the next pass, up to MAX_ATTEMPTS; then it is marked dead.
        this.log.error(`${c.name} failed on ${r.type} ${r.id}: ${(err as Error).message}`);
        await this.recordFailure(c.name, r.id, err as Error).catch((e) => this.log.error(`cannot record failure: ${e.message}`));
      }
    }
    return handled;
  }
}
