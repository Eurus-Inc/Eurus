import { Inject, Injectable, OnModuleInit } from '@nestjs/common';
import { createHash } from 'node:crypto';
import { CONFIG, Config } from '../../chassis/config';
import { Db } from '../../chassis/db';
import { uuid7 } from '../../chassis/ids';
import { ObjectStore } from '../../chassis/objectstore';
import { Outbox } from '../../chassis/outbox';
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

  /** Listens for the answers from ingestion and records them on the document. */
  onModuleInit(): void {
    this.outbox.consume('dataset', ['eurus.ingestion.document.indexed.v1', 'eurus.ingestion.document.failed.v1'], async (e, tx) => {
      // The event names a tenant; the key goes into SQL as a schema name, so it must be checked first.
      if (!isValidOrgKey(e.orgKey)) throw new Error('event has an invalid org key');
      await tx.query(`SET LOCAL search_path TO "t_${e.orgKey}", platform, public`);
      const d = e.data as { documentId: string; chunkCount?: number; status?: string; errorCode?: string };
      if (e.type.endsWith('indexed.v1')) {
        await tx.query(
          'UPDATE documents SET status = $2, chunk_count = $3, error_code = NULL, updated_at = now() WHERE document_id = $1',
          [d.documentId, d.status ?? 'indexed', d.chunkCount ?? 0],
        );
      } else {
        await tx.query("UPDATE documents SET status = 'failed', error_code = $2, updated_at = now() WHERE document_id = $1", [
          d.documentId,
          d.errorCode ?? 'EUR-ING-1000',
        ]);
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
   * Stores a file, records the document and queues indexing, all in one transaction.
   * Identical bytes in a dataset are one document: a concurrent duplicate resolves to the existing row
   * (INSERT ... ON CONFLICT), and the loser removes the file it stored. Re-uploading a document that failed
   * indexing retries it.
   */
  async upload(ctx: TenantContext, datasetId: string, name: string, mediaType: string, body: Buffer) {
    const checksum = createHash('sha256').update(body).digest('hex');
    // Files written during this call. If the transaction fails, they are removed so nothing is left orphaned.
    const objectKeys: string[] = [];
    try {
      return await this.db.withTenant(ctx, async (tx) => {
        // FOR SHARE keeps the dataset from being deleted while this upload is in flight.
        const ds = await tx.query('SELECT 1 FROM datasets WHERE dataset_id = $1 FOR SHARE', [datasetId]);
        if (!ds.rowCount) throw notFound('EUR-DS-4041', 'Dataset');

        const existing = async () =>
          (await tx.query('SELECT * FROM documents WHERE dataset_id = $1 AND checksum_sha256 = $2 FOR UPDATE', [datasetId, checksum])).rows[0];
        const announce = (documentId: string, title: string, objectKey: string) =>
          this.outbox.publish(tx, {
            orgKey: ctx.orgKey,
            type: 'eurus.dataset.document.uploaded.v1',
            subject: `${ctx.orgKey}/document/${documentId}`,
            // title and objectKey ride along because the worker has no service credential yet to look them up.
            data: { datasetId, documentId, contentVersion: 1, docType: mediaType, title, objectKey },
          });

        const dup = await existing();
        if (dup) {
          if (dup.status !== 'failed') return { created: false, document: toDocument(dup) };
          // The same file after a failed attempt: try again with the stored copy.
          const { rows } = await tx.query(
            "UPDATE documents SET status = 'indexing', error_code = NULL, updated_at = now() WHERE document_id = $1 RETURNING *",
            [dup.document_id],
          );
          await announce(dup.document_id, dup.title, dup.object_key);
          return { created: true, document: toDocument(rows[0]) };
        }

        const documentId = uuid7();
        const objectKey = `t-${ctx.orgKey}/${datasetId}/${documentId}`;
        objectKeys.push(objectKey);
        await this.objects.put(objectKey, body);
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
        await announce(documentId, name, objectKey);
        return { created: true, document: toDocument(inserted.rows[0]) };
      });
    } catch (err) {
      // The transaction rolled back, so no row points at the files stored above.
      await Promise.all(objectKeys.map((k) => this.objects.remove(k).catch(() => undefined)));
      throw err;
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
    await this.objects.remove(objectKey);
  }
}
