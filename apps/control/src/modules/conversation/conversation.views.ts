// Turns database rows (snake_case) into the API's JSON shapes (camelCase). The only place that translates.
//
// What is deliberately NOT returned:
//   - answer_meta (model class, usage, latency): ordinary users do not see it (MBD FR-CHAT-012 BR2); an "answer
//     details" view for privileged roles comes with governance;
//   - content_hash, lease times and other bookkeeping the client has no use for.

import { Row } from './conversation.repository';

const iso = (d: Date | null | undefined) => (d ? d.toISOString() : null);

export function toConversation(r: Row) {
  return {
    id: r.id as string,
    title: (r.title ?? null) as string | null,
    titleSource: r.title_source as 'auto' | 'user',
    status: r.status as string,
    mode: r.mode as string,
    datasetIds: (r.dataset_ids ?? []) as string[],
    turnCount: r.last_turn_no as number,
    lastActivityAt: iso(r.last_activity_at),
    createdAt: iso(r.created_at),
    updatedAt: iso(r.updated_at),
  };
}

/** One message. The optional counts and feedback come from the history and versions queries. */
export function toMessage(r: Row) {
  const assistant = r.role === 'assistant';
  return {
    id: r.id as string,
    conversationId: r.conversation_id as string,
    turnId: r.turn_id as string,
    seq: r.seq as number,
    turnNo: (r.turn_no ?? null) as number | null,
    role: r.role as 'user' | 'assistant',
    status: r.status as string,
    text: r.text as string,
    format: r.format as string,
    ...(assistant
      ? {
          answerStatus: (r.answer_status ?? null) as string | null,
          finishReason: (r.finish_reason ?? null) as string | null,
          errorCode: (r.error_code ?? null) as string | null,
          citations: r.citations as unknown[],
          variant: { index: r.variant_index as number, count: (r.variant_count ?? null) as number | null, selected: r.selected as boolean },
          cancelRequested: r.cancel_requested_at != null,
          myFeedback: r.feedback_value ? { value: r.feedback_value, reasonCode: r.feedback_reason ?? null, comment: r.feedback_comment ?? null } : null,
        }
      : {
          // The "‹ 2 / 2 ›" switcher on an edited question (section 7.6).
          version: r.version_no != null ? { no: r.version_no as number, count: (r.version_count ?? null) as number | null } : undefined,
        }),
    createdAt: iso(r.created_at),
    finishedAt: iso(r.finished_at),
  };
}

export function toSettings(s: { deleteWindow: string; retentionDays: number; maxUserMessageChars: number; updatedBy: string | null; updatedAt: string | null }) {
  return { deleteWindow: s.deleteWindow, retentionDays: s.retentionDays, maxUserMessageChars: s.maxUserMessageChars, updatedAt: s.updatedAt };
}
