import { Inject, Injectable } from '@nestjs/common';
import { CONFIG, Config } from '../../chassis/config';
import { Db } from '../../chassis/db';
import { isUuid, uuid7 } from '../../chassis/ids';
import { invalid, notFound, Problem } from '../../chassis/problem';
import { PageQuery, pageOf, ts } from '../../chassis/pagination';
import { TenantContext } from '../../chassis/tenant-context';
import { DatasetService } from '../dataset';
import './migrations';

const iso = (d: Date) => d.toISOString();
const toConversation = (r: Record<string, any>) => ({
  conversationId: r.conversation_id as string,
  title: (r.title ?? null) as string | null,
  datasetIds: r.dataset_ids as string[],
  status: r.status as string,
  createdAt: iso(r.created_at),
  updatedAt: iso(r.updated_at),
});
const toMessage = (r: Record<string, any>) => ({
  messageId: r.message_id as string,
  conversationId: r.conversation_id as string,
  seq: r.seq as number,
  role: r.role as string,
  content: r.content as string,
  citations: r.citations as unknown[],
  answerMeta: r.answer_meta as Record<string, unknown>,
  createdAt: iso(r.created_at),
});

export interface MessagesAppend {
  user: { content: string };
  assistant: { messageId?: string; content: string; citations?: unknown[]; answerMeta?: Record<string, unknown> };
}

@Injectable()
export class ConversationService {
  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(CONFIG) private readonly config: Config,
    @Inject(DatasetService) private readonly datasets: DatasetService,
  ) {}

  async create(ctx: TenantContext, input: { datasetIds: string[]; title?: string }) {
    const unique = [...new Set(input.datasetIds)];
    const found = await this.datasets.existingIds(ctx, unique);
    const missing = unique.filter((id) => !found.includes(id));
    if (missing.length) {
      throw invalid('Some datasets do not exist', missing.map((id) => ({ pointer: '/datasetIds', code: 'not_found', message: id })));
    }
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query(
        'INSERT INTO conversations (conversation_id, owner_id, title, dataset_ids) VALUES ($1, $2, $3, $4) RETURNING *',
        [uuid7(), ctx.userId, input.title ?? null, unique],
      );
      return toConversation(rows[0]);
    });
  }

  async list(ctx: TenantContext, q: PageQuery) {
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query(
        `SELECT *, ${ts('created_at')} AS ts FROM conversations
          WHERE owner_id = $1 AND ($2::timestamptz IS NULL OR (created_at, conversation_id) < ($2::timestamptz, $3::uuid))
          ORDER BY created_at DESC, conversation_id DESC LIMIT $4`,
        [ctx.userId, q.after?.t ?? null, q.after?.id ?? null, q.limit + 1],
      );
      const page = pageOf(this.config.cursorSecret, 'conversations', rows, q.limit, (r) => ({ t: r.ts, id: r.conversation_id }));
      return { items: page.items.map(toConversation), page: page.page };
    });
  }

  /** Owner only. Anyone else, in this or another tenant, gets 404 so existence is not revealed. */
  async get(ctx: TenantContext, id: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const { rows } = await tx.query('SELECT * FROM conversations WHERE conversation_id = $1 AND owner_id = $2', [id, ctx.userId]);
      if (!rows.length) throw notFound('EUR-CHAT-4041', 'Conversation');
      return toConversation(rows[0]);
    });
  }

  async messages(ctx: TenantContext, id: string, q: PageQuery) {
    return this.db.withTenant(ctx, async (tx) => {
      const own = await tx.query('SELECT 1 FROM conversations WHERE conversation_id = $1 AND owner_id = $2', [id, ctx.userId]);
      if (!own.rowCount) throw notFound('EUR-CHAT-4041', 'Conversation');
      // Oldest first. The cursor carries the last seq as "t".
      const { rows } = await tx.query(
        `SELECT * FROM messages WHERE conversation_id = $1 AND ($2::int IS NULL OR seq > $2::int) ORDER BY seq LIMIT $3`,
        [id, q.after ? Number.parseInt(q.after.t, 10) : null, q.limit + 1],
      );
      const page = pageOf(this.config.cursorSecret, 'messages', rows, q.limit, (r) => ({ t: String(r.seq), id: r.message_id }));
      return { items: page.items.map(toMessage), page: page.page };
    });
  }

  /** Used by the orchestrator: stores one question and its answer as the next two messages. */
  async append(ctx: TenantContext, id: string, input: MessagesAppend) {
    const assistantId = input.assistant.messageId ?? uuid7();
    if (!isUuid(assistantId)) throw invalid('assistant.messageId must be a UUID');
    try {
      return await this.appendTx(ctx, id, input, assistantId);
    } catch (err) {
      if ((err as { code?: string }).code === '23505') {
        throw new Problem(409, 'EUR-API-0409', 'This message id was already stored; the turn may have been saved by an earlier attempt');
      }
      throw err;
    }
  }

  private async appendTx(ctx: TenantContext, id: string, input: MessagesAppend, assistantId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      // Lock the conversation row so two turns cannot take the same seq numbers.
      const own = await tx.query(
        'SELECT 1 FROM conversations WHERE conversation_id = $1 AND owner_id = $2 FOR UPDATE',
        [id, ctx.userId],
      );
      if (!own.rowCount) throw notFound('EUR-CHAT-4041', 'Conversation');
      const { rows: top } = await tx.query('SELECT coalesce(max(seq), 0)::int AS n FROM messages WHERE conversation_id = $1', [id]);
      const n = top[0].n as number;
      const insert = `INSERT INTO messages (message_id, conversation_id, seq, role, content, citations, answer_meta)
                      VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING *`;
      const u = await tx.query(insert, [uuid7(), id, n + 1, 'user', input.user.content, '[]', '{}']);
      const a = await tx.query(insert, [
        assistantId, id, n + 2, 'assistant', input.assistant.content,
        JSON.stringify(input.assistant.citations ?? []), JSON.stringify(input.assistant.answerMeta ?? {}),
      ]);
      await tx.query('UPDATE conversations SET updated_at = now() WHERE conversation_id = $1', [id]);
      return { items: [toMessage(u.rows[0]), toMessage(a.rows[0])] };
    });
  }
}
