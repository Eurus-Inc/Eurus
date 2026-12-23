// All SQL of the conversation module. Nothing else touches its tables.
//
// Every method runs inside the caller's transaction (`tx`), which the services open with Db.withTenant, so each
// statement only ever sees one tenant's schema. Every method that reads or changes a conversation also takes the
// owner and puts it in the WHERE clause (rule R4): a row is never fetched first and checked afterwards, so a missing
// check cannot leak another user's chat.
//
// Times always come from the database clock (now()), never from this process, so a lease or an order never depends
// on the clock of whichever server handled the request.

import { Injectable } from '@nestjs/common';
import { Tx } from '../../chassis/db';
import { ts } from '../../chassis/pagination';
import { DEFAULT_SETTINGS, DELETE_WINDOWS, DeleteWindow, LEASE_SECONDS, SESSION_IDLE_MINUTES } from './conversation.limits';

/** A database row as returned by pg. Column names are snake_case; conversation.views.ts turns them into API shapes. */
export type Row = Record<string, any>;

/** The tenant's conversation settings, with defaults filled in when an admin never saved any. */
export interface Settings {
  deleteWindow: DeleteWindow;
  retentionDays: number;
  maxUserMessageChars: number;
  updatedBy: string | null;
  updatedAt: string | null;
}

/** Selects one message together with the facts about its turn and conversation that every check needs. */
const MESSAGE_WITH_TURN = `
  SELECT m.*, t.turn_no, t.version_no, t.superseded_at, t.session_number, t.question_number, t.parent_turn_id,
         c.status AS conversation_status,
         (SELECT count(*)::int FROM messages v WHERE v.turn_id = m.turn_id AND v.role = 'assistant') AS variant_count,
         (SELECT count(*)::int FROM turns s WHERE s.conversation_id = t.conversation_id
             AND s.parent_turn_id IS NOT DISTINCT FROM t.parent_turn_id) AS version_count
    FROM messages m
    JOIN turns t ON t.id = m.turn_id
    JOIN conversations c ON c.id = m.conversation_id`;

@Injectable()
export class ConversationRepository {
  // ---------------------------------------------------------------- settings

  async getSettings(tx: Tx): Promise<Settings> {
    const { rows } = await tx.query('SELECT * FROM conversation_settings WHERE id');
    const r = rows[0];
    if (!r) return { ...DEFAULT_SETTINGS, updatedBy: null, updatedAt: null };
    return {
      deleteWindow: r.delete_window,
      retentionDays: r.retention_days,
      maxUserMessageChars: r.max_user_message_chars,
      updatedBy: r.updated_by,
      updatedAt: (r.updated_at as Date).toISOString(),
    };
  }

  /** Creates the settings row if it is missing and locks it, so two admins saving at once take turns. */
  async lockSettings(tx: Tx): Promise<void> {
    await tx.query('INSERT INTO conversation_settings (id) VALUES (true) ON CONFLICT (id) DO NOTHING');
    await tx.query('SELECT 1 FROM conversation_settings WHERE id FOR UPDATE');
  }

  async saveSettings(tx: Tx, s: Omit<Settings, 'updatedBy' | 'updatedAt'>, userId: string): Promise<void> {
    await tx.query(
      `INSERT INTO conversation_settings (id, delete_window, retention_days, max_user_message_chars, updated_by, updated_at)
       VALUES (true, $1, $2, $3, $4, now())
       ON CONFLICT (id) DO UPDATE SET delete_window = $1, retention_days = $2, max_user_message_chars = $3,
                                      updated_by = $4, updated_at = now()`,
      [s.deleteWindow, s.retentionDays, s.maxUserMessageChars, userId],
    );
  }

  // ---------------------------------------------------------------- conversations

  /** Inserts a conversation. Returns undefined if the id is already taken (the caller decides what that means). */
  async insertConversation(tx: Tx, c: { id: string; ownerId: string; title: string | null; titleSource: 'auto' | 'user'; mode: string; datasetIds: string[] }): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `INSERT INTO conversations (id, owner_id, title, title_source, mode, dataset_ids)
       VALUES ($1, $2, $3, $4, $5, $6::uuid[]) ON CONFLICT (id) DO NOTHING RETURNING *`,
      [c.id, c.ownerId, c.title, c.titleSource, c.mode, c.datasetIds],
    );
    return rows[0];
  }

  /** The caller's conversation, unless it is deleted. */
  async findConversation(tx: Tx, id: string, ownerId: string): Promise<Row | undefined> {
    const { rows } = await tx.query("SELECT * FROM conversations WHERE id = $1 AND owner_id = $2 AND status <> 'deleted'", [id, ownerId]);
    return rows[0];
  }

  /** The caller's conversations, newest activity first. (last_activity_at, id) is a total order, so pages never overlap. */
  async listConversations(tx: Tx, ownerId: string, after: { t: string; id: string } | null, limit: number): Promise<Row[]> {
    const { rows } = await tx.query(
      `SELECT *, ${ts('last_activity_at')} AS ts FROM conversations
        WHERE owner_id = $1 AND status <> 'deleted'
          AND ($2::timestamptz IS NULL OR (last_activity_at, id) < ($2::timestamptz, $3::uuid))
        ORDER BY last_activity_at DESC, id DESC LIMIT $4`,
      [ownerId, after?.t ?? null, after?.id ?? null, limit],
    );
    return rows;
  }

  async rename(tx: Tx, id: string, ownerId: string, title: string): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `UPDATE conversations SET title = $3, title_source = 'user', updated_at = now()
        WHERE id = $1 AND owner_id = $2 AND status <> 'deleted' RETURNING *`,
      [id, ownerId, title],
    );
    return rows[0];
  }

  /** Hides the conversation now and fixes the date it will be removed for good (decision D-4ac). */
  async softDelete(tx: Tx, id: string, ownerId: string, window: DeleteWindow): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `UPDATE conversations SET status = 'deleted', deleted_at = now(), purge_at = now() + $3::interval, updated_at = now()
        WHERE id = $1 AND owner_id = $2 AND status <> 'deleted' RETURNING *`,
      [id, ownerId, DELETE_WINDOWS[window]],
    );
    return rows[0];
  }

  /**
   * The first statement of every turn request. In ONE statement it checks the owner (R4) and that the conversation is
   * open, LOCKS the conversation row (so other turn requests for this conversation wait their turn), hands out the
   * next order numbers (R3), moves the activity time forward and, for a question, stamps the session (ADR-355).
   * Returns undefined when nothing matched: missing, not the caller's, deleted or closed.
   */
  async lockAndAllocate(tx: Tx, id: string, ownerId: string, a: { messages: number; turns: number; question: boolean }): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `UPDATE conversations SET
          last_seq = last_seq + $3,
          last_turn_no = last_turn_no + $4,
          question_count = question_count + CASE WHEN $5 THEN 1 ELSE 0 END,
          session_number = CASE WHEN $5 AND (last_user_message_at IS NULL OR now() - last_user_message_at >= make_interval(mins => $6))
                                THEN session_number + 1 ELSE session_number END,
          session_started_at = CASE WHEN $5 AND (last_user_message_at IS NULL OR now() - last_user_message_at >= make_interval(mins => $6))
                                THEN now() ELSE session_started_at END,
          last_user_message_at = CASE WHEN $5 THEN now() ELSE last_user_message_at END,
          last_activity_at = greatest(last_activity_at, now()),
          updated_at = now()
        WHERE id = $1 AND owner_id = $2 AND status = 'open'
        RETURNING *`,
      [id, ownerId, a.messages, a.turns, a.question, SESSION_IDLE_MINUTES],
    );
    return rows[0];
  }

  /**
   * Locks the conversation a message belongs to (the caller's, not deleted) and returns its id. Every transaction that
   * changes both a conversation and its messages takes the conversation lock FIRST (begin, delete, finalize, select),
   * so two of them can never wait on each other in opposite order (a deadlock).
   */
  async lockConversationOfMessage(tx: Tx, messageId: string, ownerId: string): Promise<string | undefined> {
    const { rows } = await tx.query(
      `SELECT c.id FROM conversations c
        WHERE c.id = (SELECT conversation_id FROM messages WHERE id = $1) AND c.owner_id = $2 AND c.status <> 'deleted'
        FOR UPDATE`,
      [messageId, ownerId],
    );
    return rows[0]?.id;
  }

  /** Activity only moves forward, so a late finalize never pushes a conversation down the list. */
  async touch(tx: Tx, id: string): Promise<void> {
    await tx.query('UPDATE conversations SET last_activity_at = greatest(last_activity_at, now()), updated_at = now() WHERE id = $1', [id]);
  }

  // ---------------------------------------------------------------- turns

  /** The newest turn that no edit has replaced: the end of the conversation as the user sees it. */
  async latestActiveTurn(tx: Tx, conversationId: string): Promise<Row | undefined> {
    const { rows } = await tx.query(
      'SELECT * FROM turns WHERE conversation_id = $1 AND superseded_at IS NULL ORDER BY turn_no DESC LIMIT 1',
      [conversationId],
    );
    return rows[0];
  }

  async insertTurn(tx: Tx, t: { id: string; conversationId: string; turnNo: number; parentTurnId: string | null; editedFromTurnId: string | null; versionNo: number; sessionNumber: number; questionNumber: number }): Promise<Row> {
    const { rows } = await tx.query(
      `INSERT INTO turns (id, conversation_id, turn_no, parent_turn_id, edited_from_turn_id, version_no, session_number, question_number)
       VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING *`,
      [t.id, t.conversationId, t.turnNo, t.parentTurnId, t.editedFromTurnId, t.versionNo, t.sessionNumber, t.questionNumber],
    );
    return rows[0];
  }

  /** The next version number among the turns that share this parent (the versions of one question). */
  async nextVersionNo(tx: Tx, conversationId: string, parentTurnId: string | null): Promise<number> {
    const { rows } = await tx.query(
      'SELECT COALESCE(max(version_no), 0) + 1 AS n FROM turns WHERE conversation_id = $1 AND parent_turn_id IS NOT DISTINCT FROM $2',
      [conversationId, parentTurnId],
    );
    return rows[0].n;
  }

  /** An edit replaced this turn. Nothing is deleted (R14): the turn and its answers are only left out of the history. */
  async supersede(tx: Tx, turnId: string): Promise<void> {
    await tx.query('UPDATE turns SET superseded_at = now() WHERE id = $1', [turnId]);
    await tx.query('UPDATE messages SET exclude_from_context = true WHERE turn_id = $1', [turnId]);
  }

  /** A turn in one of the caller's (not deleted) conversations. */
  async findTurn(tx: Tx, conversationId: string, turnId: string, ownerId: string): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `SELECT t.* FROM turns t JOIN conversations c ON c.id = t.conversation_id
        WHERE t.id = $1 AND t.conversation_id = $2 AND c.owner_id = $3 AND c.status <> 'deleted'`,
      [turnId, conversationId, ownerId],
    );
    return rows[0];
  }

  /** Every version of the question that `turn` belongs to, oldest first. */
  async versionsOf(tx: Tx, turn: Row): Promise<Row[]> {
    const { rows } = await tx.query(
      'SELECT * FROM turns WHERE conversation_id = $1 AND parent_turn_id IS NOT DISTINCT FROM $2 ORDER BY version_no',
      [turn.conversation_id, turn.parent_turn_id],
    );
    return rows;
  }

  // ---------------------------------------------------------------- messages

  async insertMessage(tx: Tx, m: { id: string; conversationId: string; turnId: string; seq: number; role: 'user' | 'assistant'; text?: string; variantIndex?: number }): Promise<Row> {
    // A question is stored as completed at once (decision D-4w). An answer starts as a placeholder that is being
    // written, with a lease: that row is the turn lock (R9).
    const { rows } = await tx.query(
      m.role === 'user'
        ? `INSERT INTO messages (id, conversation_id, turn_id, seq, role, status, text, finished_at)
           VALUES ($1, $2, $3, $4, 'user', 'completed', $5, now()) RETURNING *`
        : `INSERT INTO messages (id, conversation_id, turn_id, seq, role, status, variant_index, lease_expires_at)
           VALUES ($1, $2, $3, $4, 'assistant', 'streaming', $5, now() + make_interval(secs => ${LEASE_SECONDS})) RETURNING *`,
      m.role === 'user' ? [m.id, m.conversationId, m.turnId, m.seq, m.text ?? ''] : [m.id, m.conversationId, m.turnId, m.seq, m.variantIndex],
    );
    return rows[0];
  }

  /**
   * Marks answers whose lease ran out as failed (R10): their writer crashed or hung. Returns them (with their turn's
   * numbers) so the caller can announce each one. With a conversation id, only that conversation (used by a new turn
   * request, which takes over); without, every conversation in the tenant (used by the sweeper).
   */
  async expireLeases(tx: Tx, conversationId: string | null): Promise<Row[]> {
    const { rows } = await tx.query(
      `WITH expired AS (
         UPDATE messages SET status = 'failed', finish_reason = 'lease_expired', error_code = 'EUR-CHAT-5040',
                exclude_from_context = true, lease_expires_at = NULL, finished_at = now()
          WHERE status = 'streaming' AND lease_expires_at < now() AND ($1::uuid IS NULL OR conversation_id = $1)
          RETURNING *)
       SELECT e.*, t.session_number, t.question_number FROM expired e JOIN turns t ON t.id = e.turn_id`,
      [conversationId],
    );
    return rows;
  }

  /** The answer being written in this conversation, if any. */
  async findStreaming(tx: Tx, conversationId: string): Promise<Row | undefined> {
    const { rows } = await tx.query("SELECT * FROM messages WHERE conversation_id = $1 AND status = 'streaming'", [conversationId]);
    return rows[0];
  }

  /** One message in one of the caller's conversations, with its turn's facts. Deleted conversations are invisible. */
  async findMessage(tx: Tx, messageId: string, ownerId: string, conversationId?: string): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `${MESSAGE_WITH_TURN} WHERE m.id = $1 AND c.owner_id = $2 AND c.status <> 'deleted' AND ($3::uuid IS NULL OR m.conversation_id = $3)`,
      [messageId, ownerId, conversationId ?? null],
    );
    return rows[0];
  }

  async maxVariant(tx: Tx, turnId: string): Promise<number> {
    const { rows } = await tx.query("SELECT COALESCE(max(variant_index), 0) AS n FROM messages WHERE turn_id = $1 AND role = 'assistant'", [turnId]);
    return rows[0].n;
  }

  /**
   * Extends the lease of an answer that is still being written and whose lease has not run out. A writer whose lease
   * already ran out has lost the answer, even if nobody took over yet (R11), so it gets nothing here.
   */
  async heartbeat(tx: Tx, messageId: string, ownerId: string): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `UPDATE messages m SET lease_expires_at = now() + make_interval(secs => ${LEASE_SECONDS})
         FROM conversations c
        WHERE m.id = $1 AND c.id = m.conversation_id AND c.owner_id = $2 AND c.status <> 'deleted'
          AND m.status = 'streaming' AND m.lease_expires_at > now()
        RETURNING m.lease_expires_at, m.cancel_requested_at`,
      [messageId, ownerId],
    );
    return rows[0];
  }

  /** Records a Stop request on an answer being written. The first request's time is kept. */
  async requestCancel(tx: Tx, messageId: string, ownerId: string): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `UPDATE messages m SET cancel_requested_at = COALESCE(m.cancel_requested_at, now())
         FROM conversations c
        WHERE m.id = $1 AND c.id = m.conversation_id AND c.owner_id = $2 AND m.status = 'streaming'
        RETURNING m.id, m.conversation_id`,
      [messageId, ownerId],
    );
    return rows[0];
  }

  /** Requests Stop on whatever answer is being written in a conversation (used by delete). */
  async requestCancelInConversation(tx: Tx, conversationId: string): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `UPDATE messages SET cancel_requested_at = COALESCE(cancel_requested_at, now())
        WHERE conversation_id = $1 AND status = 'streaming' RETURNING id`,
      [conversationId],
    );
    return rows[0];
  }

  /** Sends the Stop signal to whoever listens (step 9's orchestrator). Delivered only if the transaction commits. */
  async notify(tx: Tx, channel: string, payload: Record<string, string>): Promise<void> {
    await tx.query('SELECT pg_notify($1, $2)', [channel, JSON.stringify(payload)]);
  }

  /**
   * Writes the final content of an answer, exactly once (R5): only an answer that is still being written, by a writer
   * whose lease is still valid (R11). Anything but a completed answer stays out of the history the model sees (owner
   * decision O9). Making a completed answer the shown one is a separate step (selectVariant), see there.
   */
  async finalize(tx: Tx, messageId: string, ownerId: string, f: { status: string; text: string; format: string; answerStatus: string | null; finishReason: string; errorCode: string | null; citations: unknown[]; answerMeta: Record<string, unknown> | null; contentHash: string }): Promise<Row | undefined> {
    const { rows } = await tx.query(
      `UPDATE messages m SET status = $3, text = $4, format = $5, answer_status = $6, finish_reason = $7, error_code = $8,
              citations = $9::jsonb, answer_meta = $10::jsonb, content_hash = $11,
              selected = false, exclude_from_context = ($3 <> 'completed'),
              lease_expires_at = NULL, finished_at = now()
         FROM conversations c
        WHERE m.id = $1 AND c.id = m.conversation_id AND c.owner_id = $2 AND c.status <> 'deleted'
          AND m.role = 'assistant' AND m.status = 'streaming' AND m.lease_expires_at > now()
        RETURNING m.id`,
      [messageId, ownerId, f.status, f.text, f.format, f.answerStatus, f.finishReason, f.errorCode, JSON.stringify(f.citations), f.answerMeta === null ? null : JSON.stringify(f.answerMeta), f.contentHash],
    );
    return rows[0];
  }

  /**
   * Makes one variant the shown one in its turn; the others stay stored but leave the history. Two statements on
   * purpose: the unique index `messages_one_selected` is checked row by row, so the old selection must be cleared
   * before the new one is set.
   */
  async selectVariant(tx: Tx, turnId: string, messageId: string): Promise<void> {
    await tx.query(
      `UPDATE messages SET selected = false, exclude_from_context = true
        WHERE turn_id = $1 AND role = 'assistant' AND id <> $2 AND (selected OR NOT exclude_from_context)`,
      [turnId, messageId],
    );
    await tx.query('UPDATE messages SET selected = true, exclude_from_context = false WHERE id = $1', [messageId]);
  }

  /**
   * The history the user sees (section 7.4): the turns no edit replaced, each with its question and ONE answer (the
   * selected variant, or the newest one while none is selected), unless all variants are asked for. Each row carries
   * the variant and version counts the UI needs, and the caller's own feedback.
   */
  async history(tx: Tx, conversationId: string, ownerId: string, o: { afterSeq: number | null; limit: number; desc: boolean; allVariants: boolean }): Promise<Row[]> {
    const { rows } = await tx.query(
      `SELECT m.*, t.turn_no, t.version_no,
              (SELECT count(*)::int FROM turns s WHERE s.conversation_id = t.conversation_id
                  AND s.parent_turn_id IS NOT DISTINCT FROM t.parent_turn_id) AS version_count,
              (SELECT count(*)::int FROM messages v WHERE v.turn_id = m.turn_id AND v.role = 'assistant') AS variant_count,
              f.value AS feedback_value, f.reason_code AS feedback_reason, f.comment AS feedback_comment
         FROM messages m
         JOIN turns t ON t.id = m.turn_id
         LEFT JOIN message_feedback f ON f.message_id = m.id AND f.user_id = $2
        WHERE m.conversation_id = $1 AND t.superseded_at IS NULL
          AND (m.role = 'user' OR $3 OR m.selected
               OR (NOT EXISTS (SELECT 1 FROM messages s WHERE s.turn_id = m.turn_id AND s.selected)
                   AND m.variant_index = (SELECT max(v.variant_index) FROM messages v WHERE v.turn_id = m.turn_id AND v.role = 'assistant')))
          AND ($4::int IS NULL OR (CASE WHEN $5 THEN m.seq < $4 ELSE m.seq > $4 END))
        ORDER BY CASE WHEN $5 THEN -m.seq ELSE m.seq END
        LIMIT $6`,
      [conversationId, ownerId, o.allVariants, o.afterSeq, o.desc, o.limit],
    );
    return rows;
  }

  /** Every message of these turns, in order, with the caller's own feedback (for the versions view). */
  async messagesOfTurns(tx: Tx, turnIds: string[], ownerId: string): Promise<Row[]> {
    const { rows } = await tx.query(
      `SELECT m.*, (SELECT count(*)::int FROM messages v WHERE v.turn_id = m.turn_id AND v.role = 'assistant') AS variant_count,
              f.value AS feedback_value, f.reason_code AS feedback_reason, f.comment AS feedback_comment
         FROM messages m LEFT JOIN message_feedback f ON f.message_id = m.id AND f.user_id = $2
        WHERE m.turn_id = ANY($1::uuid[]) ORDER BY m.seq`,
      [turnIds, ownerId],
    );
    return rows;
  }

  // ---------------------------------------------------------------- turn requests (no request is applied twice, R2)

  /**
   * Claims a client request id. Two identical requests arriving together queue on the primary key: the second waits
   * until the first commits, then sees its row (and replays it) or, if the first rolled back, claims the id itself.
   * Returns false when the id was already claimed.
   */
  async claimRequest(tx: Tx, r: { ownerId: string; clientRequestId: string; requestHash: string; kind: string; conversationId: string; turnId: string; userMessageId: string | null; assistantMessageId: string }): Promise<boolean> {
    const { rowCount } = await tx.query(
      `INSERT INTO turn_requests (owner_id, client_request_id, request_hash, kind, conversation_id, turn_id, user_message_id, assistant_message_id)
       VALUES ($1, $2, $3, $4, $5, $6, $7, $8) ON CONFLICT (owner_id, client_request_id) DO NOTHING`,
      [r.ownerId, r.clientRequestId, r.requestHash, r.kind, r.conversationId, r.turnId, r.userMessageId, r.assistantMessageId],
    );
    return rowCount === 1;
  }

  async findRequest(tx: Tx, ownerId: string, clientRequestId: string): Promise<Row | undefined> {
    const { rows } = await tx.query('SELECT * FROM turn_requests WHERE owner_id = $1 AND client_request_id = $2', [ownerId, clientRequestId]);
    return rows[0];
  }

  /** Facts about an earlier request's rows, for replaying its answer with the CURRENT state. */
  async requestState(tx: Tx, req: Row): Promise<{ turn: Row | undefined; user: Row | undefined; assistant: Row | undefined; conversation: Row | undefined }> {
    const turn = (await tx.query('SELECT * FROM turns WHERE id = $1', [req.turn_id])).rows[0];
    const user = req.user_message_id ? (await tx.query('SELECT * FROM messages WHERE id = $1', [req.user_message_id])).rows[0] : undefined;
    const assistant = (await tx.query('SELECT * FROM messages WHERE id = $1', [req.assistant_message_id])).rows[0];
    const conversation = (await tx.query("SELECT * FROM conversations WHERE id = $1 AND owner_id = $2 AND status <> 'deleted'", [req.conversation_id, req.owner_id])).rows[0];
    return { turn, user, assistant, conversation };
  }

  // ---------------------------------------------------------------- feedback

  async upsertFeedback(tx: Tx, messageId: string, userId: string, f: { value: string; reasonCode: string | null; comment: string | null }): Promise<Row> {
    const { rows } = await tx.query(
      `INSERT INTO message_feedback (message_id, user_id, value, reason_code, comment) VALUES ($1, $2, $3, $4, $5)
       ON CONFLICT (message_id, user_id) DO UPDATE SET value = $3, reason_code = $4, comment = $5, updated_at = now()
       RETURNING *`,
      [messageId, userId, f.value, f.reasonCode, f.comment],
    );
    return rows[0];
  }

  async deleteFeedback(tx: Tx, messageId: string, userId: string): Promise<boolean> {
    const { rowCount } = await tx.query('DELETE FROM message_feedback WHERE message_id = $1 AND user_id = $2', [messageId, userId]);
    return (rowCount ?? 0) > 0;
  }

  // ---------------------------------------------------------------- purge and retention (the sweeper)

  /** Removes up to `batch` deleted conversations whose removal date has come. Everything under them goes by cascade. */
  async purgeDeleted(tx: Tx, batch: number): Promise<number> {
    const { rowCount } = await tx.query(
      `DELETE FROM conversations WHERE id IN (
         SELECT id FROM conversations WHERE status = 'deleted' AND purge_at <= now() ORDER BY purge_at LIMIT $1)
         AND status = 'deleted' AND purge_at <= now()`,
      [batch],
    );
    return rowCount ?? 0;
  }

  /**
   * Removes up to `batch` conversations with no activity for `days` days, and returns their ids for the events.
   * The condition is repeated on the outer DELETE: if a user asks a question in such a conversation while this runs,
   * PostgreSQL re-checks only the outer WHERE on the changed row, and the conversation the user just resumed stays.
   */
  async purgeInactive(tx: Tx, days: number, batch: number): Promise<string[]> {
    const { rows } = await tx.query(
      `DELETE FROM conversations WHERE id IN (
         SELECT id FROM conversations WHERE status <> 'deleted' AND last_activity_at < now() - make_interval(days => $1)
          ORDER BY last_activity_at LIMIT $2)
         AND status <> 'deleted' AND last_activity_at < now() - make_interval(days => $1)
       RETURNING id`,
      [days, batch],
    );
    return rows.map((r) => r.id as string);
  }
}
