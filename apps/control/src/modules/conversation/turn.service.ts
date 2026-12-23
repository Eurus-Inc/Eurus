// The turn engine: the four calls the orchestrator (step 9) makes while it answers a question.
//
//   begin     store the question and reserve the answer row, in one transaction. The reserved row IS the turn lock:
//             the database allows only one answer per conversation to be "streaming" (rule R9).
//   heartbeat renew the answer's lease every ~20 s. A writer that stops renewing loses the answer after 60 s, and the
//             next request (or the sweeper) marks it failed, so a crash never blocks a conversation for long (R10).
//   cancel    record a Stop request and signal it (PostgreSQL NOTIFY); the heartbeat reply repeats it as a backstop.
//   finalize  write the answer's final content, exactly once, and only while the lease is still held (R5, R11).
//
// Until step 9 exists, the tests play the orchestrator. In the pilot these routes accept the user's own token
// (decision D-4x); they must be blocked at the edge, and step 9 moves them to a service identity.

import { Inject, Injectable } from '@nestjs/common';
import { Db, Tx } from '../../chassis/db';
import { notFound, Problem } from '../../chassis/problem';
import { TenantContext } from '../../chassis/tenant-context';
import { CANCEL_CHANNEL, MAX_TURNS, MAX_VARIANTS, PROVISIONAL_TITLE } from './conversation.limits';
import { ConversationEvents } from './conversation.events';
import { ConversationRepository, Row } from './conversation.repository';
import { BeginInput, FinalizeInput, sha256, stableStringify } from './conversation.validate';
import { toMessage } from './conversation.views';
import { DatasetService } from '../dataset';

const notFoundChat = () => notFound('EUR-CHAT-4041', 'Conversation or message');
const invalidTarget = (detail: string) => new Problem(409, 'EUR-CHAT-4093', detail);

/** What begin returns, both the first time and when a repeated request is replayed. */
function beginResult(conversationId: string, turn: Row, user: Row | undefined, assistant: Row, replayed: boolean) {
  return {
    conversationId,
    turnId: turn.id as string,
    turnNo: turn.turn_no as number,
    versionNo: turn.version_no as number,
    userMessage: user ? { id: user.id as string, seq: user.seq as number } : null,
    assistantMessage: {
      id: assistant.id as string,
      seq: assistant.seq as number,
      variantIndex: assistant.variant_index as number,
      status: assistant.status as string,
      leaseExpiresAt: assistant.lease_expires_at ? (assistant.lease_expires_at as Date).toISOString() : null,
    },
    sessionNumber: turn.session_number as number,
    questionNumber: turn.question_number as number,
    replayed,
  };
}

/** pg reports a broken unique rule as error code 23505, naming the constraint. */
function uniqueViolation(err: unknown): string | undefined {
  const e = err as { code?: string; constraint?: string };
  return e?.code === '23505' ? (e.constraint ?? '') : undefined;
}

@Injectable()
export class TurnService {
  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(ConversationRepository) private readonly repo: ConversationRepository,
    @Inject(ConversationEvents) private readonly events: ConversationEvents,
    @Inject(DatasetService) private readonly datasets: DatasetService,
  ) {}

  /**
   * Starts a turn: ask (a new question), regenerate (another answer to the latest question; Retry after a failure or
   * Stop is the same thing) or edit (replace the latest question; the old one is kept as an earlier version).
   * The order of the steps matters, and each step says why.
   */
  async begin(ctx: TenantContext, input: BeginInput) {
    // The fingerprint of the request, without its id: the same id with a different body is a client bug (422).
    const { clientRequestId, ...rest } = input;
    const requestHash = sha256(stableStringify(rest));
    const conversationId = input.conversationId === 'new' ? input.newConversation!.id : input.conversationId;

    // A request seen before is replayed BEFORE anything else is checked (R2): its answer must not change because an
    // admin lowered the question limit or a dataset was deleted after it first succeeded. The dataset check asks the
    // dataset module in its own transaction, so it needs this small look-up of its own.
    if (input.newConversation?.datasetIds?.length) {
      const seen = await this.db.withTenant(ctx, (tx) => this.repo.findRequest(tx, ctx.userId, clientRequestId));
      if (!seen) await this.assertDatasetsExist(ctx, input.newConversation.datasetIds);
    }

    try {
      return await this.db.withTenant(ctx, async (tx) => {
        if (await this.repo.findRequest(tx, ctx.userId, clientRequestId)) return this.replay(tx, ctx, clientRequestId, requestHash);

        const settings = await this.repo.getSettings(tx);
        if (input.userMessage && input.userMessage.text.length > settings.maxUserMessageChars) {
          throw new Problem(400, 'EUR-CHAT-4002', `The question is longer than ${settings.maxUserMessageChars} characters`);
        }

        // A regenerated answer joins the turn of the answer it replaces, so that turn is needed for the claim below.
        const target = input.targetMessageId ? await this.repo.findMessage(tx, input.targetMessageId, ctx.userId, conversationId) : undefined;
        if (input.targetMessageId && !target) throw notFoundChat();

        // 1. Claim the request id before writing anything. A duplicate arriving at the same moment (which the look-up
        //    above could not see yet) waits here for the first one, then replays its result instead of racing it (R2).
        const claimed = await this.repo.claimRequest(tx, {
          ownerId: ctx.userId,
          clientRequestId,
          requestHash,
          kind: input.kind,
          conversationId,
          turnId: input.kind === 'regenerate' ? target!.turn_id : input.turnId!,
          userMessageId: input.userMessage?.id ?? null,
          assistantMessageId: input.assistantMessageId,
        });
        if (!claimed) return this.replay(tx, ctx, clientRequestId, requestHash);

        // 2. Create the conversation when asked to, in the same transaction, so a retried "new chat" never makes two.
        if (input.conversationId === 'new') {
          const n = input.newConversation!;
          const created = await this.repo.insertConversation(tx, {
            id: n.id,
            ownerId: ctx.userId,
            title: n.title ?? input.userMessage!.text.trim().slice(0, PROVISIONAL_TITLE),
            titleSource: n.title ? 'user' : 'auto',
            mode: n.mode ?? 'standard',
            datasetIds: n.datasetIds ?? [],
          });
          if (!created) {
            // Your own conversation: say so. Someone else's: "not found", so the reply never confirms it exists (R4).
            if (await this.repo.findConversation(tx, n.id, ctx.userId)) throw new Problem(409, 'EUR-API-0409', 'That conversation already exists; use its id instead of "new"');
            throw notFoundChat();
          }
          await this.events.conversationCreated(tx, ctx.orgKey, created);
        }

        // 3. Lock the conversation and hand out numbers, in one statement. From here until commit, every other turn
        //    request for this conversation waits, so "is an answer being written?" below cannot race.
        const question = input.kind !== 'regenerate';
        const conv = await this.repo.lockAndAllocate(tx, conversationId, ctx.userId, { messages: question ? 2 : 1, turns: question ? 1 : 0, question });
        if (!conv) {
          if (await this.repo.findConversation(tx, conversationId, ctx.userId)) throw new Problem(409, 'EUR-CHAT-4092', 'The conversation is not open');
          throw notFoundChat();
        }

        // 4. Take over an abandoned answer: its writer stopped renewing the lease (R10).
        for (const m of await this.repo.expireLeases(tx, conversationId)) await this.events.messageCreated(tx, ctx.orgKey, m);

        // 5. One answer at a time (R9). Throwing rolls back everything above, including the claim, so the client may
        //    send the same request again once the answer is done.
        const active = await this.repo.findStreaming(tx, conversationId);
        if (active) {
          throw new Problem(409, 'EUR-CHAT-4091', 'An answer is still being written in this conversation; stop it or wait for it', undefined, undefined, {
            activeTurnId: active.turn_id,
            activeMessageId: active.id,
          });
        }

        // 6. The writes for each kind of request.
        const latest = await this.repo.latestActiveTurn(tx, conversationId);
        let turn: Row;
        let user: Row | undefined;
        let variant = 1;
        if (input.kind === 'regenerate') {
          if (!latest || target!.role !== 'assistant' || target!.turn_id !== latest.id) {
            throw invalidTarget('Only an answer to the latest question can be regenerated');
          }
          const used = await this.repo.maxVariant(tx, latest.id);
          if (used >= MAX_VARIANTS) throw new Problem(409, 'EUR-CHAT-4096', `This question already has ${MAX_VARIANTS} answers`);
          // The current selection stays until the new variant completes (decision D-4p).
          turn = latest;
          variant = used + 1;
        } else {
          if (conv.last_turn_no > MAX_TURNS) throw new Problem(409, 'EUR-CHAT-4097', `A conversation can have at most ${MAX_TURNS} turns; start a new one`);
          let parent = latest?.id ?? null;
          let editedFrom: string | null = null;
          let version = 1;
          if (input.kind === 'edit') {
            if (!latest || target!.role !== 'user' || target!.turn_id !== latest.id) throw invalidTarget('Only the latest question can be edited');
            // The old question and its answers stay, as version N of this question (R14); the new one sits next to it.
            await this.repo.supersede(tx, latest.id);
            parent = latest.parent_turn_id;
            editedFrom = latest.id;
            version = await this.repo.nextVersionNo(tx, conversationId, parent);
          }
          turn = await this.repo.insertTurn(tx, {
            id: input.turnId!,
            conversationId,
            turnNo: conv.last_turn_no,
            parentTurnId: parent,
            editedFromTurnId: editedFrom,
            versionNo: version,
            sessionNumber: conv.session_number,
            questionNumber: conv.question_count,
          });
          user = await this.repo.insertMessage(tx, { id: input.userMessage!.id, conversationId, turnId: turn.id, seq: conv.last_seq - 1, role: 'user', text: input.userMessage!.text });
          await this.events.messageCreated(tx, ctx.orgKey, { ...user, session_number: turn.session_number, question_number: turn.question_number });
        }
        const assistant = await this.repo.insertMessage(tx, { id: input.assistantMessageId, conversationId, turnId: turn.id, seq: conv.last_seq, role: 'assistant', variantIndex: variant });
        return beginResult(conversationId, turn, user, assistant, false);
      });
    } catch (err) {
      // The unique index is the backstop if two transactions ever got past step 5 together.
      const constraint = uniqueViolation(err);
      if (constraint === 'messages_one_active') throw new Problem(409, 'EUR-CHAT-4091', 'An answer is still being written in this conversation');
      if (constraint !== undefined) throw new Problem(409, 'EUR-API-0409', 'An id in this request is already in use');
      throw err;
    }
  }

  /** A request id seen before: the same body gets the original result with the CURRENT state; another body gets 422. */
  private async replay(tx: Tx, ctx: TenantContext, clientRequestId: string, requestHash: string) {
    const req = await this.repo.findRequest(tx, ctx.userId, clientRequestId);
    if (!req) throw new Problem(409, 'EUR-API-0409', 'The request could not be matched; send it again');
    if (req.request_hash !== requestHash) throw new Problem(422, 'EUR-API-0422', 'This clientRequestId was already used for a different request');
    const s = await this.repo.requestState(tx, req);
    if (!s.conversation || !s.turn || !s.assistant) throw notFoundChat();
    return beginResult(req.conversation_id, s.turn, s.user, s.assistant, true);
  }

  private async assertDatasetsExist(ctx: TenantContext, ids: string[]) {
    const found = new Set(await this.datasets.existingIds(ctx, ids));
    if (ids.some((id) => !found.has(id))) throw notFound('EUR-DS-4041', 'Dataset');
  }

  /** Renews the lease. The reply also says whether Stop was requested (the backstop for a missed NOTIFY). */
  async heartbeat(ctx: TenantContext, messageId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const renewed = await this.repo.heartbeat(tx, messageId, ctx.userId);
      if (renewed) return { messageId, leaseExpiresAt: (renewed.lease_expires_at as Date).toISOString(), cancelRequested: renewed.cancel_requested_at != null };
      const m = await this.repo.findMessage(tx, messageId, ctx.userId);
      if (!m) throw notFoundChat();
      // Finished, taken over, or its lease already ran out: this writer no longer owns the answer (R11).
      throw new Problem(409, 'EUR-CHAT-4095', 'This answer is no longer being written by you; stop writing it', undefined, undefined, { messageStatus: m.status });
    });
  }

  /**
   * Stop. The column is the record (it survives anything), NOTIFY is the fast path (step 9 listens), and the
   * heartbeat reply is the backstop. Stopping an answer that already finished changes nothing.
   */
  async requestCancel(ctx: TenantContext, messageId: string) {
    return this.db.withTenant(ctx, async (tx) => {
      const hit = await this.repo.requestCancel(tx, messageId, ctx.userId);
      if (hit) {
        // Ids only (R13). Delivered to listeners when this transaction commits, and not at all if it rolls back.
        await this.repo.notify(tx, CANCEL_CHANNEL, { orgKey: ctx.orgKey, conversationId: hit.conversation_id, messageId });
        return { messageId, status: 'streaming', cancelRequested: true };
      }
      const m = await this.repo.findMessage(tx, messageId, ctx.userId);
      if (!m) throw notFoundChat();
      return { messageId, status: m.status as string, cancelRequested: m.cancel_requested_at != null };
    });
  }

  /** Writes the final answer once. A retried finalize with the same content is recognised by its hash and replayed. */
  async finalize(ctx: TenantContext, messageId: string, input: FinalizeInput) {
    const contentHash = sha256(stableStringify(input));
    return this.db.withTenant(ctx, async (tx) => {
      // Conversation first, then message: the same lock order as begin and delete, so they never deadlock.
      if (!(await this.repo.lockConversationOfMessage(tx, messageId, ctx.userId))) throw notFoundChat();
      const done = await this.repo.finalize(tx, messageId, ctx.userId, { ...input, contentHash });
      const m = await this.repo.findMessage(tx, messageId, ctx.userId);
      if (!m) throw notFoundChat();
      if (!done) {
        if (m.role !== 'assistant') throw invalidTarget('Only an answer can be finalized');
        if (m.status !== 'streaming' && m.content_hash === contentHash) return { message: toMessage(m), replayed: true };
        // Finished differently, taken over, or the lease ran out: the stored answer is never overwritten (R5, R11).
        throw new Problem(409, 'EUR-CHAT-4095', 'This answer is no longer being written by you', undefined, undefined, { messageStatus: m.status });
      }
      // A completed answer becomes the one shown (decision D-4p); the other variants stay stored but leave the history.
      if (m.status === 'completed') await this.repo.selectVariant(tx, m.turn_id, m.id);
      await this.repo.touch(tx, m.conversation_id);
      await this.events.messageCreated(tx, ctx.orgKey, m);
      return { message: toMessage({ ...m, selected: m.status === 'completed' }), replayed: false };
    });
  }
}
