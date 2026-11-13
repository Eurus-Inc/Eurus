import { Inject, Injectable, OnModuleInit } from '@nestjs/common';
import { createHash } from 'node:crypto';
import { CONFIG, Config } from '../../chassis/config';
import { Db } from '../../chassis/db';
import { uuid7 } from '../../chassis/ids';
import { notFound } from '../../chassis/problem';
import { ObjectStore } from '../../chassis/objectstore';
import { Outbox } from '../../chassis/outbox';
import { PageQuery, pageOf, ts } from '../../chassis/pagination';
import { TenantContext } from '../../chassis/tenant-context';
import './migrations';

export const SUPPORTED_MEDIA_TYPES = ['text/plain', 'text/markdown', 'application/pdf'] as const;

const iso = (d: Date) => d.toISOString();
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

  onModuleInit(): void {
    this.outbox.consume('dataset', ['eurus.ingestion.document.indexed.v1', 'eurus.ingestion.document.failed.v1'], async (e, tx) => {
      await tx.query(`SET LOCAL search_path TO "t_${e.orgKey}", platform, public`);
      const d = e.data as { documentId: string; chunkCount?: number; status?: string; errorCode?: string };
      if (e.type.endsWith('indexed.v1')) {
        await tx.query(
          "UPDATE documents SET status = $2, chunk_count = $3, error_code = NULL, updated_at = now() WHERE document_id = $1",
          [d.documentId, d.status ?? 'indexed', d.chunkCount ?? 0],
        );
      } else {
        await tx.query(
          "UPDATE documents SET status = 'failed', error_code = $2, updated_at = now() WHERE document_id = $1",
          [d.documentId, d.errorCode ?? 'EUR-ING-1000'],
        );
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
      const { rows } = await tx.query(
        `SELECT *, ${ts('created_at')} AS ts FROM datasets
          WHERE ($1::timestamptz IS NULL OR (created_at, dataset_id) < ($1::timestamptz, $2::uuid))
          ORDER BY created_at DESC, dataset_id DESC LIMIT $3`,
        [q.after?.t ?? null, q.after?.id ?? null, q.limit + 1],
      );
      const page = pageOf(this.config.cursorSecret, rows, q.limit, (r) => ({ t: r.ts, id: r.dataset_id }));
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

  /** Public interface for other modules: which of these dataset ids exist in the tenant? */
  async existingIds(ctx: TenantContext, ids: string[]): Promise<string[]> {
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query('SELECT dataset_id FROM datasets WHERE dataset_id = ANY($1::uuid[])', [ids]);
      return rows.map((r) => r.dataset_id as string);
    });
  }

  /** Stores a file, records the document and queues indexing in one transaction. */
  async upload(ctx: TenantContext, datasetId: string, name: string, mediaType: string, body: Buffer) {
    const checksum = createHash('sha256').update(body).digest('hex');
    return this.db.withTenant(ctx, async (tx) => {
      const ds = await tx.query('SELECT 1 FROM datasets WHERE dataset_id = $1', [datasetId]);
      if (!ds.rowCount) throw notFound('EUR-DS-4041', 'Dataset');

      const dup = await tx.query('SELECT * FROM documents WHERE dataset_id = $1 AND checksum_sha256 = $2', [datasetId, checksum]);
      if (dup.rowCount) return { created: false, document: toDocument(dup.rows[0]) };

      const documentId = uuid7();
      const objectKey = `t-${ctx.orgKey}/${datasetId}/${documentId}`;
      await this.objects.put(objectKey, body);
      const { rows } = await tx.query(
        `INSERT INTO documents (document_id, dataset_id, title, media_type, size_bytes, checksum_sha256, object_key, status, created_by)
         VALUES ($1, $2, $3, $4, $5, $6, $7, 'indexing', $8) RETURNING *`,
        [documentId, datasetId, name, mediaType, body.length, checksum, objectKey, ctx.userId],
      );
      await this.outbox.publish(tx, {
        orgKey: ctx.orgKey,
        type: 'eurus.dataset.document.uploaded.v1',
        subject: `${ctx.orgKey}/document/${documentId}`,
        // title and objectKey ride along because the worker has no service credential yet to look them up.
        data: { datasetId, documentId, contentVersion: 1, docType: mediaType, title: name, objectKey },
      });
      return { created: true, document: toDocument(rows[0]) };
    });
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
      const page = pageOf(this.config.cursorSecret, rows, q.limit, (r) => ({ t: r.ts, id: r.document_id }));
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
}

