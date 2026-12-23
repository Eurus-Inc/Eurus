// The events this module publishes, built in one place so their shape matches contracts/events/ exactly.
//
// Rule R13: events carry ids, statuses and numbers only, never the text of a question, an answer or a feedback
// comment. Events are kept for days and read by other modules, so content in them would leak out of the store.
// The contract schemas forbid extra fields (additionalProperties: false), so a text field cannot slip in unnoticed.

import { Inject, Injectable } from '@nestjs/common';
import { Tx } from '../../chassis/db';
import { Outbox } from '../../chassis/outbox';
import { Row } from './conversation.repository';

const PREFIX = 'eurus.conversation';

@Injectable()
export class ConversationEvents {
  constructor(@Inject(Outbox) private readonly outbox: Outbox) {}

  private publish(tx: Tx, orgKey: string, type: string, conversationId: string, data: Record<string, unknown>) {
    return this.outbox.publish(tx, { orgKey, type: `${PREFIX}.${type}`, subject: `${orgKey}/conversation/${conversationId}`, data });
  }

  conversationCreated(tx: Tx, orgKey: string, c: Row) {
    return this.publish(tx, orgKey, 'conversation.created.v1', c.id, { conversationId: c.id, ownerId: c.owner_id, mode: c.mode, datasetIds: c.dataset_ids ?? [] });
  }

  conversationUpdated(tx: Tx, orgKey: string, conversationId: string, fields: string[]) {
    return this.publish(tx, orgKey, 'conversation.updated.v1', conversationId, { conversationId, fields });
  }

  conversationDeleted(tx: Tx, orgKey: string, conversationId: string, reason: 'user' | 'retention') {
    return this.publish(tx, orgKey, 'conversation.deleted.v1', conversationId, { conversationId, reason });
  }

  /**
   * A message reached its final state (decision D-4v): a question when it is stored, an answer when it is finalized
   * or abandoned. `m` must carry its turn's session_number and question_number.
   */
  messageCreated(tx: Tx, orgKey: string, m: Row) {
    const data: Record<string, unknown> = {
      conversationId: m.conversation_id,
      turnId: m.turn_id,
      messageId: m.id,
      role: m.role,
      status: m.status,
      sessionNumber: m.session_number,
      questionNumber: m.question_number,
    };
    if (m.role === 'assistant') {
      data.variantIndex = m.variant_index;
      if (m.answer_status) data.answerStatus = m.answer_status;
      if (m.finish_reason) data.finishReason = m.finish_reason;
      if (m.error_code) data.errorCode = m.error_code;
      // Only the token counts travel, for usage analytics; nothing else from the answer details.
      const usage = m.answer_meta?.usage;
      if (usage && typeof usage === 'object') {
        data.usage = {
          ...(Number.isInteger(usage.inputTokens) ? { inputTokens: usage.inputTokens } : {}),
          ...(Number.isInteger(usage.outputTokens) ? { outputTokens: usage.outputTokens } : {}),
        };
      }
    }
    return this.publish(tx, orgKey, 'message.created.v1', m.conversation_id, data);
  }

  feedbackSubmitted(tx: Tx, orgKey: string, f: { conversationId: string; messageId: string; value: string | null; reasonCode: string | null; withdrawn: boolean }) {
    // The comment is never included (R13).
    return this.publish(tx, orgKey, 'feedback.submitted.v1', f.conversationId, f);
  }

  settingsUpdated(tx: Tx, orgKey: string, s: { changedFields: string[]; deleteWindow: string; retentionDays: number; maxUserMessageChars: number; updatedBy: string }) {
    return this.outbox.publish(tx, { orgKey, type: `${PREFIX}.settings.updated.v1`, subject: `${orgKey}/conversation-settings`, data: s });
  }
}
