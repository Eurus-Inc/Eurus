// Background clean-up for the dataset module (review items B5 and B11, decisions D-3b and D-3o).
//
// Two jobs, each run by ONE replica at a time (a session advisory lock; another replica skips the round):
//
//   Stuck documents, every minute. A document that has been `indexing` for longer than the timeout (default 30 min)
//   lost its worker: a crash, a parked event, a lost message. It is announced again as a NEW attempt (so a late answer
//   from the old attempt is ignored, see the consumer in dataset.service.ts), or marked `failed` with EUR-DS-4081 once
//   it has used all its attempts (default 3). Every row is changed with a compare-and-set on its status and age, so a
//   document that moved on meanwhile is never touched. Onyx never times out hung work; this is the lesson.
//
//   Orphan files, every 24 hours. A file with no document row pointing at it (a failed upload whose clean-up could
//   not confirm, or a delete whose file removal failed) is removed once it is older than an hour. The hour protects an
//   upload that has written its file but not yet committed its row.
//
// Both jobs touch many tenants. Following decision 0012, they do it as each tenant in turn: a TenantContext for one
// tenant at a time (`tenantContextForJob`), and only through Db.withTenant, exactly like a request.

import { Inject, Injectable, Logger, OnApplicationBootstrap, OnModuleDestroy } from '@nestjs/common';
import { CONFIG, Config } from '../../chassis/config';
import { Db } from '../../chassis/db';
import { ObjectStore } from '../../chassis/objectstore';
import { Outbox } from '../../chassis/outbox';
import { tenantContextForJob } from '../../chassis/tenant-context';

const STUCK_EVERY_MS = 60_000;
const ORPHANS_EVERY_MS = 24 * 60 * 60_000;
/** A file younger than this is never treated as an orphan: its upload may still be committing. */
export const ORPHAN_MIN_AGE_MS = 60 * 60_000;
const STUCK_LOCK = 7340021;
const ORPHAN_LOCK = 7340022;

@Injectable()
export class DatasetSweeper implements OnApplicationBootstrap, OnModuleDestroy {
  private readonly log = new Logger('DatasetSweeper');
  private timers: NodeJS.Timeout[] = [];

  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(CONFIG) private readonly config: Config,
    @Inject(Outbox) private readonly outbox: Outbox,
    @Inject(ObjectStore) private readonly objects: ObjectStore,
  ) {}

  onApplicationBootstrap(): void {
    if (process.env.EURUS_CONTROL_BACKGROUND_DISABLED === '1') return;
    const every = (ms: number, job: () => Promise<unknown>, name: string) => {
      const t = setInterval(() => void job().catch((e) => this.log.error(`${name} failed: ${(e as Error).message}`)), ms);
      t.unref();
      this.timers.push(t);
    };
    every(STUCK_EVERY_MS, () => this.sweepStuck(), 'stuck-document sweep');
    every(ORPHANS_EVERY_MS, () => this.sweepOrphans(), 'orphan-file sweep');
  }

  onModuleDestroy(): void {
    for (const t of this.timers) clearInterval(t);
  }

  private async activeTenants(): Promise<{ org_key: string; org_id: string }[]> {
    return (await this.db.platformQuery<{ org_key: string; org_id: string }>("SELECT org_key, org_id FROM platform.orgs WHERE status = 'active' ORDER BY org_key")).rows;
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

  /** One round of the stuck-document job. Returns what it did (undefined if another replica holds the job). */
  async sweepStuck(): Promise<{ retried: number; failed: number } | undefined> {
    return this.db.withSessionLock(STUCK_LOCK, async () => {
      let retried = 0;
      let failed = 0;
      const { indexingTimeoutMinutes: minutes, maxIndexingAttempts: maxAttempts } = this.config;
      for (const org of await this.activeTenants()) {
        const ctx = tenantContextForJob(org.org_key, org.org_id, 'dataset-sweeper');
        // One tenant's problem (a schema being dropped while the tenant is removed, a half-provisioned tenant) must not
        // stop the sweep for every other tenant: log it and move on. Each tenant is its own transaction, so a failure
        // here undoes only that tenant's changes.
        await this.forEachTenant(org.org_key, () => this.db.withTenant(ctx, async (tx) => {
          // Out of attempts: give up with a clear code.
          const gaveUp = await tx.query(
            `UPDATE documents SET status = 'failed', error_code = 'EUR-DS-4081', updated_at = now()
              WHERE status = 'indexing' AND updated_at < now() - make_interval(mins => $1) AND attempt >= $2`,
            [minutes, maxAttempts],
          );
          failed += gaveUp.rowCount ?? 0;
          // Attempts left: start a new attempt and announce it again.
          const again = await tx.query(
            `UPDATE documents SET attempt = attempt + 1, updated_at = now()
              WHERE status = 'indexing' AND updated_at < now() - make_interval(mins => $1) AND attempt < $2
              RETURNING document_id, dataset_id, title, object_key, media_type, attempt`,
            [minutes, maxAttempts],
          );
          for (const d of again.rows) {
            await this.outbox.publish(tx, {
              orgKey: org.org_key,
              type: 'eurus.dataset.document.uploaded.v1',
              subject: `${org.org_key}/document/${d.document_id}`,
              data: { datasetId: d.dataset_id, documentId: d.document_id, contentVersion: 1, attempt: d.attempt, docType: d.media_type, title: d.title, objectKey: d.object_key },
            });
          }
          retried += again.rowCount ?? 0;
        }));
      }
      if (retried || failed) this.log.warn(`stuck documents: ${retried} retried, ${failed} failed after ${maxAttempts} attempts`);
      return { retried, failed };
    });
  }

  /** One round of the orphan-file job. Returns how many files were removed (undefined if another replica holds it). */
  async sweepOrphans(now: number = Date.now()): Promise<number | undefined> {
    return this.db.withSessionLock(ORPHAN_LOCK, async () => {
      let removed = 0;
      for (const org of await this.activeTenants()) {
        const old = (await this.objects.list(`t-${org.org_key}/`)).filter((o) => now - o.modifiedAt.getTime() >= ORPHAN_MIN_AGE_MS);
        if (!old.length) continue;
        const ctx = tenantContextForJob(org.org_key, org.org_id, 'dataset-sweeper');
        // If we cannot read this tenant's documents, we cannot know which files are orphans, so we keep them all.
        const referenced = await this.forEachTenant(org.org_key, () =>
          this.db.withTenant(ctx, async (tx) => {
            const { rows } = await tx.query('SELECT object_key FROM documents WHERE object_key = ANY($1)', [old.map((o) => o.key)]);
            return new Set(rows.map((r) => r.object_key as string));
          }),
        );
        if (!referenced) continue;
        for (const o of old) {
          if (referenced.has(o.key)) continue;
          await this.objects.remove(o.key);
          removed++;
        }
      }
      if (removed) this.log.warn(`orphan files removed: ${removed}`);
      return removed;
    });
  }
}
