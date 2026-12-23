// Conversations as the user sees them: create, list, read, rename, delete; the history with its variants and edit
// versions; thumbs feedback; and the tenant's conversation settings.
// Specification: specs/conversation.md (step 4), from MBD §6.5 and §17.4 to §17.7.
//
// Only the owner ever sees a conversation (owner decision O7). Anyone else, in this tenant or another, gets 404,
// never 403, because a 403 would confirm that the conversation exists (rule R4).

import { Inject, Injectable } from '@nestjs/common';
import { CONFIG, Config } from '../../chassis/config';
import { Db, Tx } from '../../chassis/db';
import { uuid7 } from '../../chassis/ids';
import { PageQuery, pageOf } from '../../chassis/pagination';
import { invalid, notFound, Problem } from '../../chassis/problem';
import { TenantContext } from '../../chassis/tenant-context';
import { DatasetService } from '../dataset';
import { CANCEL_CHANNEL, FEEDBACK_REASONS } from './conversation.limits';
import { ConversationEvents } from './conversation.events';
import { ConversationRepository, Row } from './conversation.repository';
import { CreateInput, FeedbackInput, SettingsInput } from './conversation.validate';
import { toConversation, toMessage, toSettings } from './conversation.views';
import './migrations';

const notFoundChat = () => notFound('EUR-CHAT-4041', 'Conversation or message');

@Injectable()
export class ConversationService {
  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(CONFIG) private readonly config: Config,
    @Inject(ConversationRepository) private readonly repo: ConversationRepository,
    @Inject(ConversationEvents) private readonly events: ConversationEvents,
    @Inject(DatasetService) private readonly datasets: DatasetService,
  ) {}

  // ---------------------------------------------------------------- conversations

  /**
   * Creates an empty conversation. The caller may choose the id, so a retried create is safe: the same id from the
   * same owner returns the conversation that already exists (`created: false`).
   */
  async create(ctx: TenantContext, input: CreateInput) {
    if (input.datasetIds?.length) {
      const found = new Set(await this.datasets.existingIds(ctx, input.datasetIds));
      if (input.datasetIds.some((id) => !found.has(id))) throw notFound('EUR-DS-4041', 'Dataset');
    }
    return this.db.withTenant(ctx, async (tx) => {
      const id = input.id ?? uuid7();
      const row = await this.repo.insertConversation(tx, {
        id,
        ownerId: ctx.userId,
        title: input.title ?? null,
        titleSource: input.title ? 'user' : 'auto',
        mode: input.mode ?? 'standard',
        datasetIds: input.datasetIds ?? [],
      });
      if (!row) {
        const existing = await this.repo.findConversation(tx, id, ctx.userId);
        if (existing) return { created: false, conversation: toConversation(existing) };
        // Someone else's id: answer as if it did not exist, so the reply never confirms another user's chat (R4).
        throw notFoundChat();
      }
      await this.events.conversationCreated(tx, ctx.orgKey, row);
      return { created: true, conversation: toConversation(row) };
    });
  }

  async list(ctx: TenantContext, q: PageQuery) {
    return this.db.withTenant(ctx, async (tx) => {
      const rows = await this.repo.listConversations(tx, ctx.userId, q.after, q.limit + 1);
      const page = pageOf(this.config.cursorSecret, 'conversations', rows, q.limit, (r) => ({ t: r.ts, id: r.id }));
      return { items: page.items.map(toConversation), page: page.page };
    });
  }

  async get(ctx: TenantContext, id: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const row = await this.repo.findConversation(tx, id, ctx.userId);
      if (!row) throw notFoundChat();
      return toConversation(row);
    });
  }

  /** A title the user chose is never replaced by an automatic one later (title_source = 'user'). */
  async rename(ctx: TenantContext, id: string, title: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const row = await this.repo.rename(tx, id, ctx.userId, title);
      if (!row) throw notFoundChat();
      await this.events.conversationUpdated(tx, ctx.orgKey, id, ['title']);
      return toConversation(row);
    });
  }

  /**
   * Hides the conversation from everyone at once (R6) and fixes the date it will be removed for good, from the
   * tenant's delete window. An answer still being written is told to stop.
   */
  async remove(ctx: TenantContext, id: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const { deleteWindow } = await this.repo.getSettings(tx);
      const row = await this.repo.softDelete(tx, id, ctx.userId, deleteWindow);
      if (!row) throw notFoundChat();
      const streaming = await this.repo.requestCancelInConversation(tx, id);
      if (streaming) await this.repo.notify(tx, CANCEL_CHANNEL, { orgKey: ctx.orgKey, conversationId: id, messageId: streaming.id });
      await this.events.conversationDeleted(tx, ctx.orgKey, id, 'user');
      return { id, purgeAt: (row.purge_at as Date).toISOString() };
    });
  }

  // ---------------------------------------------------------------- history, variants, versions

  /**
   * The history: questions in order, each with one answer (the selected variant, or all variants on request). Questions
   * replaced by an edit are left out; the edited question carries `version: {no, count}` instead (section 7.6).
   * Paged by message number with a signed cursor.
   */
  async history(ctx: TenantContext, conversationId: string, q: PageQuery, opts: { desc: boolean; allVariants: boolean }) {
    const afterSeq = q.after ? Number(q.after.t) : null;
    if (afterSeq !== null && !Number.isInteger(afterSeq)) throw invalid('cursor is not valid');
    return this.db.withTenant(ctx, async (tx) => {
      if (!(await this.repo.findConversation(tx, conversationId, ctx.userId))) throw notFoundChat();
      const rows = await this.repo.history(tx, conversationId, ctx.userId, { afterSeq, limit: q.limit + 1, desc: opts.desc, allVariants: opts.allVariants });
      const kind = `messages:${opts.desc ? 'desc' : 'asc'}:${opts.allVariants ? 'all' : 'selected'}`;
      const page = pageOf(this.config.cursorSecret, kind, rows, q.limit, (r) => ({ t: String(r.seq), id: r.id }));
      return { items: page.items.map(toMessage), page: page.page };
    });
  }

  async getMessage(ctx: TenantContext, conversationId: string, messageId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const m = await this.repo.findMessage(tx, messageId, ctx.userId, conversationId);
      if (!m) throw notFoundChat();
      return toMessage(m);
    });
  }

  /** Shows an earlier completed answer instead of the current one (MBD §17.7.2). Earlier edit versions are read-only. */
  async selectVariant(ctx: TenantContext, conversationId: string, messageId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      // Lock the conversation first, as finalize does, so a select and a finishing answer take turns.
      if (!(await this.repo.lockConversationOfMessage(tx, messageId, ctx.userId))) throw notFoundChat();
      const m = await this.repo.findMessage(tx, messageId, ctx.userId, conversationId);
      if (!m) throw notFoundChat();
      if (m.role !== 'assistant' || m.status !== 'completed' || m.superseded_at) {
        throw new Problem(409, 'EUR-CHAT-4093', 'Only a completed answer of a current question can be selected');
      }
      await this.repo.selectVariant(tx, m.turn_id, m.id);
      return toMessage({ ...m, selected: true });
    });
  }

  /**
   * Every version of one question, oldest first: the original and each edit, with all their answers and the caller's
   * feedback. Nothing an edit replaced is ever lost (R14); only the current version is marked `current`.
   */
  async versions(ctx: TenantContext, conversationId: string, turnId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const turn = await this.repo.findTurn(tx, conversationId, turnId, ctx.userId);
      if (!turn) throw notFoundChat();
      const turns = await this.repo.versionsOf(tx, turn);
      const messages = await this.repo.messagesOfTurns(tx, turns.map((t) => t.id), ctx.userId);
      const items = turns.map((t: Row) => {
        const own: Row[] = messages.filter((m) => m.turn_id === t.id).map((m) => ({ ...m, turn_no: t.turn_no }));
        const question = own.find((m) => m.role === 'user');
        return {
          turnId: t.id as string,
          turnNo: t.turn_no as number,
          versionNo: t.version_no as number,
          current: t.superseded_at === null,
          question: question ? toMessage({ ...question, version_no: t.version_no, version_count: turns.length }) : null,
          answers: own.filter((m) => m.role === 'assistant').map(toMessage),
        };
      });
      return { items };
    });
  }

  // ---------------------------------------------------------------- feedback

  feedbackReasons() {
    return { items: [...FEEDBACK_REASONS] };
  }

  /** Thumbs up or down on a completed answer of a current question. Sending it again replaces it (AC-CNV-02). */
  async putFeedback(ctx: TenantContext, messageId: string, input: FeedbackInput) {
    return this.db.withTenant(ctx, async (tx) => {
      const m = await this.feedbackTarget(tx, ctx, messageId);
      const f = await this.repo.upsertFeedback(tx, messageId, ctx.userId, input);
      await this.events.feedbackSubmitted(tx, ctx.orgKey, { conversationId: m.conversation_id, messageId, value: f.value, reasonCode: f.reason_code, withdrawn: false });
      return { messageId, value: f.value as string, reasonCode: (f.reason_code ?? null) as string | null, comment: (f.comment ?? null) as string | null, updatedAt: (f.updated_at as Date).toISOString() };
    });
  }

  /** Withdraws feedback. Answers 204 even when there was none, so a retried withdraw is harmless. */
  async deleteFeedback(ctx: TenantContext, messageId: string): Promise<void> {
    await this.db.withTenant(ctx, async (tx) => {
      const m = await this.feedbackTarget(tx, ctx, messageId);
      if (await this.repo.deleteFeedback(tx, messageId, ctx.userId)) {
        await this.events.feedbackSubmitted(tx, ctx.orgKey, { conversationId: m.conversation_id, messageId, value: null, reasonCode: null, withdrawn: true });
      }
    });
  }

  private async feedbackTarget(tx: Tx, ctx: TenantContext, messageId: string): Promise<Row> {
    const m = await this.repo.findMessage(tx, messageId, ctx.userId);
    if (!m) throw notFoundChat();
    if (m.role !== 'assistant' || m.status !== 'completed' || m.superseded_at) {
      throw new Problem(409, 'EUR-CHAT-4093', 'Feedback is only for a completed answer of a current question');
    }
    return m;
  }

  // ---------------------------------------------------------------- settings

  async getSettings(ctx: TenantContext) {
    return this.db.withTenant(ctx, async (tx) => toSettings(await this.repo.getSettings(tx)));
  }

  /**
   * Changes the tenant's settings (tenant admins only). A new delete window applies to conversations deleted from now
   * on; those already deleted keep the removal date they were given (decision D-4ac).
   */
  async putSettings(ctx: TenantContext, input: SettingsInput) {
    return this.db.withTenant(ctx, async (tx) => {
      // Two admins saving at once take turns here, so neither change is lost.
      await this.repo.lockSettings(tx);
      const current = await this.repo.getSettings(tx);
      const next = {
        deleteWindow: input.deleteWindow ?? current.deleteWindow,
        retentionDays: input.retentionDays ?? current.retentionDays,
        maxUserMessageChars: input.maxUserMessageChars ?? current.maxUserMessageChars,
      };
      const changedFields = (Object.keys(next) as (keyof typeof next)[]).filter((k) => next[k] !== current[k]);
      await this.repo.saveSettings(tx, next, ctx.userId);
      if (changedFields.length) await this.events.settingsUpdated(tx, ctx.orgKey, { changedFields, ...next, updatedBy: ctx.userId });
      return toSettings(await this.repo.getSettings(tx));
    });
  }
}
