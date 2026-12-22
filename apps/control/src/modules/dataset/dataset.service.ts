import { Inject, Injectable, Logger, OnModuleInit } from '@nestjs/common';
import { createHash } from 'node:crypto';
import { CONFIG, Config } from '../../chassis/config';
import { Db, Tx } from '../../chassis/db';
import { isUuid, uuid7 } from '../../chassis/ids';
import { ObjectStore } from '../../chassis/objectstore';
import { Outbox, PermanentError } from '../../chassis/outbox';
import { PageQuery, pageOf, ts } from '../../chassis/pagination';
import { notFound, Problem } from '../../chassis/problem';
import { isValidOrgKey, TenantContext } from '../../chassis/tenant-context';
import './migrations';

export const SUPPORTED_MEDIA_TYPES = ['text/plain', 'text/markdown', 'application/pdf'] as const;

const iso = (d: Date) => d.toISOString();

// Database rows use snake_case; the API uses camelCase. These two functions are the only place that translates.
const toDataset = (r: Record<string, any>) => ({
  datasetId: r.dataset_id as string,
  name: r.name as string,
  description: (r.description ?? null) as string | null,
  status: r.status as string,
  createdAt: iso(r.created_at),
  updatedAt: iso(r.updated_at),
});
const toDocument = (r: Record<string, any>) => ({
  documentId: r.document_id as string,
  datasetId: r.dataset_id as string,
  title: r.title as string,
  mediaType: r.media_type as string,
  sizeBytes: Number(r.size_bytes),
  status: r.status as string,
  chunkCount: r.chunk_count as number,
  errorCode: (r.error_code ?? null) as string | null,
  createdAt: iso(r.created_at),
  updatedAt: iso(r.updated_at),
});

@Injectable()
export class DatasetService implements OnModuleInit {
  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(CONFIG) private readonly config: Config,
    @Inject(ObjectStore) private readonly objects: ObjectStore,
    @Inject(Outbox) private readonly outbox: Outbox,
  ) {}

  private readonly log = new Logger('Dataset');

  /**
   * Listens for the answers from ingestion and records them on the document. Three guards (decisions D-3i, B6, B12):
   *   - a malformed event or an invalid org key can never succeed, so it is parked at once (PermanentError);
   *   - a result is applied only if the document is still `indexing` AND the event names the current attempt, so a
   *     late answer from an earlier attempt cannot overwrite a newer one;
   *   - an `indexed` answer for a document that no longer exists re-announces the deletion, so ingestion removes the
   *     chunks it has just written (the delete raced the indexing).
   */
  onModuleInit(): void {
    this.outbox.consume('dataset', ['eurus.ingestion.document.indexed.v1', 'eurus.ingestion.document.failed.v1'], async (e, tx) => {
      // The event names a tenant; the key goes into SQL as a schema name, so it must be checked first.
      if (!isValidOrgKey(e.orgKey)) throw new PermanentError('event has an invalid org key');
      const d = e.data as { datasetId?: unknown; documentId?: unknown; attempt?: unknown; chunkCount?: unknown; status?: unknown; errorCode?: unknown };
      if (!isUuid(d.documentId) || !isUuid(d.datasetId) || !Number.isInteger(d.attempt)) {
        throw new PermanentError('event payload is missing datasetId, documentId or attempt');
      }
      await tx.query(`SET LOCAL search_path TO "t_${e.orgKey}", platform, public`);
      const indexed = e.type.endsWith('indexed.v1');
      const updated = indexed
        ? await tx.query(
            `UPDATE documents SET status = $3, chunk_count = $4, error_code = NULL, updated_at = now()
              WHERE document_id = $1 AND attempt = $2 AND status = 'indexing'`,
            [d.documentId, d.attempt, d.status === 'partially_indexed' ? 'partially_indexed' : 'indexed', Number.isInteger(d.chunkCount) ? d.chunkCount : 0],
          )
        : await tx.query(
            `UPDATE documents SET status = 'failed', error_code = $3, updated_at = now()
              WHERE document_id = $1 AND attempt = $2 AND status = 'indexing'`,
            [d.documentId, d.attempt, typeof d.errorCode === 'string' ? d.errorCode : 'EUR-ING-1000'],
          );
      if (updated.rowCount) return;
      const still = await tx.query('SELECT attempt, status FROM documents WHERE document_id = $1', [d.documentId]);
      if (!still.rowCount && indexed) {
        // The document was deleted while it was being indexed: ask ingestion again to remove what it just wrote.
        await this.outbox.publish(tx, {
          orgKey: e.orgKey,
          type: 'eurus.dataset.document.deleted.v1',
          subject: `${e.orgKey}/document/${d.documentId}`,
          data: { datasetId: d.datasetId as string, documentId: d.documentId as string },
        });
        this.log.warn(`late "indexed" for deleted document ${d.documentId}; deletion re-announced`);
      } else if (still.rowCount) {
        this.log.warn(`stale result for document ${d.documentId} (attempt ${d.attempt}, now attempt ${still.rows[0].attempt}, ${still.rows[0].status}); ignored`);
      }
    });
  }

  async createDataset(ctx: TenantContext, input: { name: string; description?: string }) {
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query(
        'INSERT INTO datasets (dataset_id, name, description, created_by) VALUES ($1, $2, $3, $4) RETURNING *',
        [uuid7(), input.name, input.description ?? null, ctx.userId],
      );
      return toDataset(rows[0]);
    });
  }

  async listDatasets(ctx: TenantContext, q: PageQuery) {
    return this.db.withTenant(ctx, async (tx) => {
      // Newest first. The (created_at, id) pair gives a total order, so paging never skips or repeats a row.
      const { rows } = await tx.query(
        `SELECT *, ${ts('created_at')} AS ts FROM datasets
          WHERE ($1::timestamptz IS NULL OR (created_at, dataset_id) < ($1::timestamptz, $2::uuid))
          ORDER BY created_at DESC, dataset_id DESC LIMIT $3`,
        [q.after?.t ?? null, q.after?.id ?? null, q.limit + 1],
      );
      const page = pageOf(this.config.cursorSecret, 'datasets', rows, q.limit, (r) => ({ t: r.ts, id: r.dataset_id }));
      return { items: page.items.map(toDataset), page: page.page };
    });
  }

  async getDataset(ctx: TenantContext, datasetId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query('SELECT * FROM datasets WHERE dataset_id = $1', [datasetId]);
      if (!rows.length) throw notFound('EUR-DS-4041', 'Dataset');
      const counts = await tx.query('SELECT status, count(*)::int AS n FROM documents WHERE dataset_id = $1 GROUP BY status', [datasetId]);
      return { ...toDataset(rows[0]), counts: Object.fromEntries(counts.rows.map((c) => [c.status, c.n])) };
    });
  }

  /** Deletes a dataset that has no documents. Delete the documents first; this never removes files by surprise. */
  async deleteDataset(ctx: TenantContext, datasetId: string): Promise<void> {
    await this.db.withTenant(ctx, async (tx) => {
      // FOR UPDATE waits for any upload that holds the dataset row (FOR SHARE) to finish, then blocks new ones.
      const ds = await tx.query('SELECT 1 FROM datasets WHERE dataset_id = $1 FOR UPDATE', [datasetId]);
      if (!ds.rowCount) throw notFound('EUR-DS-4041', 'Dataset');
      const docs = await tx.query('SELECT 1 FROM documents WHERE dataset_id = $1 LIMIT 1', [datasetId]);
      if (docs.rowCount) throw new Problem(409, 'EUR-API-0409', 'The dataset still has documents; delete them first');
      await tx.query('DELETE FROM datasets WHERE dataset_id = $1', [datasetId]);
    });
  }

  /** Public interface for other modules: which of these dataset ids exist in the tenant? */
  async existingIds(ctx: TenantContext, ids: string[]): Promise<string[]> {
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query('SELECT dataset_id FROM datasets WHERE dataset_id = ANY($1::uuid[])', [ids]);
      return rows.map((r) => r.dataset_id as string);
    });
  }

  /**
   * Stores a file, records the document and queues indexing. The document row and the "uploaded" event commit in one
   * transaction; the FILE cannot be part of a database transaction, so it is written first and removed again if the
   * transaction fails (review A6: "row and event commit together; the file is compensated").
   * Identical bytes in a dataset are one document: a concurrent duplicate resolves to the existing row
   * (INSERT ... ON CONFLICT), and the loser removes the file it stored. Re-uploading a document that failed
   * indexing retries it.
   */
  async upload(ctx: TenantContext, datasetId: string, name: string, mediaType: string, body: Buffer) {
    const checksum = createHash('sha256').update(body).digest('hex');
    // Files written during this call. If the transaction fails, they are removed, but ONLY if no committed row points
    // at them (see removeIfUnreferenced): when a commit's reply is lost, the row may exist after all (D-3d).
    const objectKeys: string[] = [];
    try {
      return await this.db.withTenant(ctx, async (tx) => {
        // FOR SHARE keeps the dataset from being deleted while this upload is in flight.
        const ds = await tx.query('SELECT 1 FROM datasets WHERE dataset_id = $1 FOR SHARE', [datasetId]);
        if (!ds.rowCount) throw notFound('EUR-DS-4041', 'Dataset');

        const existing = async () =>
          (await tx.query('SELECT * FROM documents WHERE dataset_id = $1 AND checksum_sha256 = $2 FOR UPDATE', [datasetId, checksum])).rows[0];
        const announce = (documentId: string, title: string, objectKey: string, attempt: number) =>
          this.outbox.publish(tx, {
            orgKey: ctx.orgKey,
            type: 'eurus.dataset.document.uploaded.v1',
            subject: `${ctx.orgKey}/document/${documentId}`,
            // title and objectKey ride along because the worker has no service credential yet to look them up.
            // `attempt` lets the worker's answer be matched to this exact try (D-3i).
            data: { datasetId, documentId, contentVersion: 1, attempt, docType: mediaType, title, objectKey },
          });

        const dup = await existing();
        if (dup) {
          if (dup.status !== 'failed') return { created: false, document: toDocument(dup) };
          // The same file after a failed attempt: try again with the stored copy, as a NEW attempt.
          const { rows } = await tx.query(
            "UPDATE documents SET status = 'indexing', error_code = NULL, attempt = attempt + 1, updated_at = now() WHERE document_id = $1 RETURNING *",
            [dup.document_id],
          );
          await announce(dup.document_id, dup.title, dup.object_key, rows[0].attempt);
          return { created: true, document: toDocument(rows[0]) };
        }

        const documentId = uuid7();
        const objectKey = `t-${ctx.orgKey}/${datasetId}/${documentId}`;
        objectKeys.push(objectKey);
        await this.objects.put(objectKey, body);
        // After the (slow) file write, so concurrent uploads only take turns for the short count-and-insert part.
        await this.assertWithinLimits(ctx, tx, body.length);
        const inserted = await tx.query(
          `INSERT INTO documents (document_id, dataset_id, title, media_type, size_bytes, checksum_sha256, object_key, status, created_by)
           VALUES ($1, $2, $3, $4, $5, $6, $7, 'indexing', $8)
           ON CONFLICT (dataset_id, checksum_sha256) DO NOTHING RETURNING *`,
          [documentId, datasetId, name, mediaType, body.length, checksum, objectKey, ctx.userId],
        );
        if (!inserted.rowCount) {
          // A concurrent request stored the same bytes first; its row wins and our file is surplus.
          await this.objects.remove(objectKey);
          return { created: false, document: toDocument(await existing()) };
        }
        await announce(documentId, name, objectKey, inserted.rows[0].attempt);
        return { created: true, document: toDocument(inserted.rows[0]) };
      });
    } catch (err) {
      await Promise.all(objectKeys.map((k) => this.removeIfUnreferenced(ctx, k)));
      throw err;
    }
  }

  /**
   * Per-tenant limits (decision D-3k), counted inside the upload transaction so they hold under concurrency: a
   * per-tenant transaction lock makes uploads of one tenant take turns at this check (uploads of different tenants do
   * not wait for each other). Fails closed: if the count cannot be made, the upload fails.
   */
  private async assertWithinLimits(ctx: TenantContext, tx: Tx, newBytes: number): Promise<void> {
    await tx.query("SELECT pg_advisory_xact_lock(7340020, hashtext('dataset-quota:' || $1))", [ctx.orgKey]);
    const { rows } = await tx.query('SELECT count(*)::int AS docs, COALESCE(sum(size_bytes), 0)::bigint AS bytes FROM documents');
    const { maxDocuments, maxBytes } = this.config.tenantLimits;
    if (rows[0].docs + 1 > maxDocuments) {
      throw new Problem(409, 'EUR-DS-4091', `This organization has reached its limit of ${maxDocuments} documents`);
    }
    if (Number(rows[0].bytes) + newBytes > maxBytes) {
      throw new Problem(409, 'EUR-DS-4091', `This organization has reached its storage limit of ${maxBytes} bytes`);
    }
  }

  /**
   * Removes a file written by a failed upload, unless a committed row points at it. The check runs on a fresh
   * connection, after the failed transaction is gone. If the check itself fails the file is kept: an orphan is
   * harmless (the orphan sweep removes it later), a missing file behind a row is not.
   */
  private async removeIfUnreferenced(ctx: TenantContext, objectKey: string): Promise<void> {
    try {
      const referenced = await this.db.withTenant(ctx, async (tx) => (await tx.query('SELECT 1 FROM documents WHERE object_key = $1', [objectKey])).rowCount);
      if (!referenced) await this.objects.remove(objectKey);
    } catch (err) {
      this.log.warn(`kept ${objectKey} after a failed upload (could not confirm it is unreferenced): ${(err as Error).message}`);
    }
  }

  async listDocuments(ctx: TenantContext, datasetId: string, q: PageQuery) {
    return this.db.withTenant(ctx, async (tx) => {
      const ds = await tx.query('SELECT 1 FROM datasets WHERE dataset_id = $1', [datasetId]);
      if (!ds.rowCount) throw notFound('EUR-DS-4041', 'Dataset');
      const { rows } = await tx.query(
        `SELECT *, ${ts('created_at')} AS ts FROM documents
          WHERE dataset_id = $1 AND ($2::timestamptz IS NULL OR (created_at, document_id) < ($2::timestamptz, $3::uuid))
          ORDER BY created_at DESC, document_id DESC LIMIT $4`,
        [datasetId, q.after?.t ?? null, q.after?.id ?? null, q.limit + 1],
      );
      const page = pageOf(this.config.cursorSecret, 'documents', rows, q.limit, (r) => ({ t: r.ts, id: r.document_id }));
      return { items: page.items.map(toDocument), page: page.page };
    });
  }

  async getDocument(ctx: TenantContext, datasetId: string, documentId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query('SELECT * FROM documents WHERE dataset_id = $1 AND document_id = $2', [datasetId, documentId]);
      if (!rows.length) throw notFound('EUR-DS-4041', 'Document');
      return toDocument(rows[0]);
    });
  }

  /**
   * Deletes the row and announces it in one transaction, then removes the file. In that order on purpose: if the
   * process dies in between, the worst case is an orphan file, never a row that points at a missing file.
   */
  async deleteDocument(ctx: TenantContext, datasetId: string, documentId: string): Promise<void> {
    const objectKey = await this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query(
        'DELETE FROM documents WHERE dataset_id = $1 AND document_id = $2 RETURNING object_key',
        [datasetId, documentId],
      );
      if (!rows.length) throw notFound('EUR-DS-4041', 'Document');
      await this.outbox.publish(tx, {
        orgKey: ctx.orgKey,
        type: 'eurus.dataset.document.deleted.v1',
        subject: `${ctx.orgKey}/document/${documentId}`,
        data: { datasetId, documentId },
      });
      return rows[0].object_key as string;
    });
    // The delete has committed. Removing the file is best effort (spec): a failure is logged and the orphan sweep
    // removes the file later. The caller still gets 204, because the document IS gone (review A1).
    await this.objects.remove(objectKey).catch((err) => this.log.warn(`could not remove ${objectKey} after delete: ${(err as Error).message}`));
  }
}
