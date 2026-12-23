// Background clean-up for the conversation module. Two jobs, each run by ONE replica at a time (a session advisory
// lock; another replica skips the round), each tenant in its own transaction, and a broken tenant is logged and skipped.
//
//   Abandoned answers, every minute. An answer whose lease ran out lost its writer (a crash, a hang). A new request in
//   that conversation would take over anyway, but a user who just reads would otherwise see "being written" for ever.
//   The job marks such answers failed (EUR-CHAT-5040) and announces them, exactly like the takeover does (R10).
//
//   Purge and retention, every hour. Deleted conversations whose removal date has come are removed for good, with
//   everything under them (turns, every edit version, messages, feedback, request records). Conversations with no
//   activity for the tenant's retention period are removed too, with a `conversation.deleted` event (reason
//   `retention`). Hourly, not daily, so the shortest delete window (24 hours) means "gone within 25 hours". This job
//   also covers suspended organisations, so a removal date shown to a user holds whatever happens to the account.
//   Rows go in batches of 500, each its own transaction, so no transaction holds locks for long.

import { Inject, Injectable, Logger, OnApplicationBootstrap, OnModuleDestroy } from '@nestjs/common';
import { Db } from '../../chassis/db';
import { tenantContextForJob } from '../../chassis/tenant-context';
import { ConversationEvents } from './conversation.events';
import { ConversationRepository } from './conversation.repository';

const LEASES_EVERY_MS = 60_000;
const PURGE_EVERY_MS = 60 * 60_000;
const LEASES_LOCK = 7340030;
const PURGE_LOCK = 7340031;
/** Rows removed per transaction. */
export const PURGE_BATCH = 500;

@Injectable()
export class ConversationSweeper implements OnApplicationBootstrap, OnModuleDestroy {
  private readonly log = new Logger('ConversationSweeper');
  private timers: NodeJS.Timeout[] = [];

  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(ConversationRepository) private readonly repo: ConversationRepository,
    @Inject(ConversationEvents) private readonly events: ConversationEvents,
  ) {}

  onApplicationBootstrap(): void {
    if (process.env.EURUS_CONTROL_BACKGROUND_DISABLED === '1') return;
    const every = (ms: number, job: () => Promise<unknown>, name: string) => {
      const t = setInterval(() => void job().catch((e) => this.log.error(`${name} failed: ${(e as Error).message}`)), ms);
      t.unref();
      this.timers.push(t);
    };
    every(LEASES_EVERY_MS, () => this.sweepLeases(), 'abandoned-answer sweep');
    every(PURGE_EVERY_MS, () => this.purge(), 'conversation purge');
  }

  onModuleDestroy(): void {
    for (const t of this.timers) clearInterval(t);
  }

  /** Tenants to work on. Purge covers every organisation, also a suspended one: a promised removal date still holds. */
  private async tenants(all: boolean): Promise<{ org_key: string; org_id: string }[]> {
    const sql = `SELECT org_key, org_id FROM platform.orgs ${all ? '' : "WHERE status = 'active'"} ORDER BY org_key`;
    return (await this.db.platformQuery<{ org_key: string; org_id: string }>(sql)).rows;
  }

  /** Runs one tenant's part of a job. A failure is logged and gives undefined, so the job carries on with the next tenant. */
  private async forEachTenant<T>(orgKey: string, fn: () => Promise<T>): Promise<T | undefined> {
    try {
      return await fn();
    } catch (e) {
      this.log.error(`tenant ${orgKey} skipped: ${(e as Error).message}`);
      return undefined;
    }
  }

  /** One round of the abandoned-answer job. Returns how many answers it failed (undefined if another replica holds it). */
  async sweepLeases(): Promise<number | undefined> {
    return this.db.withSessionLock(LEASES_LOCK, async () => {
      let failed = 0;
      for (const org of await this.tenants(false)) {
        const ctx = tenantContextForJob(org.org_key, org.org_id, 'conversation-sweeper');
        await this.forEachTenant(org.org_key, () =>
          this.db.withTenant(ctx, async (tx) => {
            const expired = await this.repo.expireLeases(tx, null);
            for (const m of expired) await this.events.messageCreated(tx, org.org_key, m);
            failed += expired.length;
          }),
        );
      }
      if (failed) this.log.warn(`abandoned answers marked failed: ${failed}`);
      return failed;
    });
  }

  /** One round of purge and retention. Returns what it removed (undefined if another replica holds the job). */
  async purge(): Promise<{ deleted: number; expired: number } | undefined> {
    return this.db.withSessionLock(PURGE_LOCK, async () => {
      let deleted = 0;
      let expired = 0;
      for (const org of await this.tenants(true)) {
        const ctx = tenantContextForJob(org.org_key, org.org_id, 'conversation-sweeper');
        await this.forEachTenant(org.org_key, async () => {
          // Deleted conversations whose window has ended. No event: the delete itself was announced already.
          for (let n = PURGE_BATCH; n === PURGE_BATCH; ) {
            n = await this.db.withTenant(ctx, (tx) => this.repo.purgeDeleted(tx, PURGE_BATCH));
            deleted += n;
          }
          // Conversations past the tenant's retention period.
          for (let n = PURGE_BATCH; n === PURGE_BATCH; ) {
            n = await this.db.withTenant(ctx, async (tx) => {
              const { retentionDays } = await this.repo.getSettings(tx);
              const ids = await this.repo.purgeInactive(tx, retentionDays, PURGE_BATCH);
              for (const id of ids) await this.events.conversationDeleted(tx, org.org_key, id, 'retention');
              return ids.length;
            });
            expired += n;
          }
        });
      }
      if (deleted || expired) this.log.warn(`conversations removed: ${deleted} after their delete window, ${expired} after retention`);
      return { deleted, expired };
    });
  }
}
