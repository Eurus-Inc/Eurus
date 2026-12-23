// Checks for the conversation module's request bodies.
//
// Same rules as chassis/validate.ts: unknown fields are refused (a typo, or an attempt to set something the caller
// must not set), and every problem is reported at once with a pointer to the field. The chassis helper covers flat
// string and id fields; the nested shapes here (a question inside a turn request, citations, answer details) need
// a few more checks, written out below.

import { createHash } from 'node:crypto';
import { isUuid } from '../../chassis/ids';
import { invalid, Problem } from '../../chassis/problem';
import {
  DELETE_WINDOWS,
  DeleteWindow,
  FEEDBACK_REASONS,
  MAX_ANSWER_META_BYTES,
  MAX_ANSWER_TEXT,
  MAX_CITATIONS,
  MAX_DATASETS,
  MAX_FEEDBACK_COMMENT,
  MAX_SNIPPET,
  MAX_TITLE,
} from './conversation.limits';

type Errors = NonNullable<Problem['errors']>;

/** Collects problems for one request body, then throws them all together. */
class Checker {
  readonly errors: Errors = [];
  constructor(private readonly base = '') {}

  add(field: string, code: string, message: string) {
    this.errors.push({ pointer: `${this.base}/${field}`, code, message });
  }

  /** Refuses fields that are not in `allowed`. Returns the body as a record, or undefined if it is not an object. */
  object(value: unknown, allowed: string[], field?: string): Record<string, unknown> | undefined {
    if (typeof value !== 'object' || value === null || Array.isArray(value)) {
      if (field === undefined) throw invalid('Body must be a JSON object');
      this.add(field, 'type', 'Must be an object');
      return undefined;
    }
    const o = value as Record<string, unknown>;
    const prefix = field === undefined ? '' : `${field}/`;
    for (const k of Object.keys(o)) if (!allowed.includes(k)) this.add(`${prefix}${k}`, 'unknown_field', 'Unknown field');
    return o;
  }

  uuid(o: Record<string, unknown>, key: string, required: boolean, prefix = ''): string | undefined {
    const v = o[key];
    if (v === undefined) {
      if (required) this.add(`${prefix}${key}`, 'required', 'Required');
      return undefined;
    }
    if (!isUuid(v)) this.add(`${prefix}${key}`, 'type', 'Must be a UUID');
    return v as string;
  }

  string(o: Record<string, unknown>, key: string, opts: { required?: boolean; min?: number; max?: number; prefix?: string } = {}): string | undefined {
    const v = o[key];
    const name = `${opts.prefix ?? ''}${key}`;
    if (v === undefined || v === null) {
      if (opts.required) this.add(name, 'required', 'Required');
      return undefined;
    }
    if (typeof v !== 'string') this.add(name, 'type', 'Must be a string');
    else if (opts.min !== undefined && v.length < opts.min) this.add(name, 'too_short', `At least ${opts.min} characters`);
    else if (opts.max !== undefined && v.length > opts.max) this.add(name, 'too_long', `At most ${opts.max} characters`);
    return v as string;
  }

  oneOf<T extends string>(o: Record<string, unknown>, key: string, values: readonly T[], required = false, prefix = ''): T | undefined {
    const v = o[key];
    if (v === undefined || v === null) {
      if (required) this.add(`${prefix}${key}`, 'required', 'Required');
      return undefined;
    }
    if (!values.includes(v as T)) this.add(`${prefix}${key}`, 'enum', `Must be one of: ${values.join(', ')}`);
    return v as T;
  }

  int(o: Record<string, unknown>, key: string, min: number, max: number, prefix = ''): number | undefined {
    const v = o[key];
    if (v === undefined) return undefined;
    if (!Number.isInteger(v) || (v as number) < min || (v as number) > max) this.add(`${prefix}${key}`, 'range', `Must be a whole number from ${min} to ${max}`);
    return v as number;
  }

  absent(o: Record<string, unknown>, key: string, why: string) {
    if (o[key] !== undefined && o[key] !== null) this.add(key, 'not_allowed', why);
  }

  done() {
    if (this.errors.length) throw invalid('Request validation failed', this.errors);
  }
}

const MODES = ['standard', 'quick', 'playground'] as const;

/** Writes JSON with object keys sorted, so two equal requests always give the same text (and the same hash). */
export function stableStringify(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(stableStringify).join(',')}]`;
  if (v && typeof v === 'object') {
    const o = v as Record<string, unknown>;
    return `{${Object.keys(o).filter((k) => o[k] !== undefined).sort().map((k) => `${JSON.stringify(k)}:${stableStringify(o[k])}`).join(',')}}`;
  }
  return JSON.stringify(v);
}

export const sha256 = (s: string) => createHash('sha256').update(s).digest('hex');

// ------------------------------------------------------------------ public bodies

export interface CreateInput {
  id?: string;
  title?: string;
  datasetIds?: string[];
  mode?: (typeof MODES)[number];
}

function datasetIds(c: Checker, o: Record<string, unknown>, key: string, prefix = ''): string[] | undefined {
  const v = o[key];
  if (v === undefined) return undefined;
  if (!Array.isArray(v) || !v.every(isUuid)) c.add(`${prefix}${key}`, 'type', 'Must be an array of UUIDs');
  else if (v.length > MAX_DATASETS) c.add(`${prefix}${key}`, 'too_long', `At most ${MAX_DATASETS} items`);
  else return [...new Set(v as string[])];
  return undefined;
}

export function parseCreate(body: unknown): CreateInput {
  const c = new Checker();
  const o = c.object(body, ['id', 'title', 'datasetIds', 'mode'])!;
  const out: CreateInput = {
    id: c.uuid(o, 'id', false),
    title: c.string(o, 'title', { min: 1, max: MAX_TITLE }),
    datasetIds: datasetIds(c, o, 'datasetIds'),
    mode: c.oneOf(o, 'mode', MODES),
  };
  c.done();
  return out;
}

export function parseRename(body: unknown): string {
  const c = new Checker();
  const o = c.object(body, ['title'])!;
  const title = c.string(o, 'title', { required: true, min: 1, max: MAX_TITLE });
  c.done();
  return title!.trim() || title!;
}

export function parseSelect(body: unknown): void {
  const c = new Checker();
  const o = c.object(body, ['selected'])!;
  if (o.selected !== true) c.add('selected', 'enum', 'Must be true (choose the variant to show)');
  c.done();
}

export interface FeedbackInput {
  value: 'up' | 'down';
  reasonCode: string | null;
  comment: string | null;
}

export function parseFeedback(body: unknown): FeedbackInput {
  const c = new Checker();
  const o = c.object(body, ['value', 'reasonCode', 'comment'])!;
  const value = c.oneOf(o, 'value', ['up', 'down'] as const, true);
  const reasonCode = c.oneOf(o, 'reasonCode', FEEDBACK_REASONS);
  const comment = c.string(o, 'comment', { max: MAX_FEEDBACK_COMMENT });
  c.done();
  return { value: value!, reasonCode: reasonCode ?? null, comment: comment ?? null };
}

export interface SettingsInput {
  deleteWindow?: DeleteWindow;
  retentionDays?: number;
  maxUserMessageChars?: number;
}

export function parseSettings(body: unknown): SettingsInput {
  const c = new Checker();
  const o = c.object(body, ['deleteWindow', 'retentionDays', 'maxUserMessageChars'])!;
  const out: SettingsInput = {
    deleteWindow: c.oneOf(o, 'deleteWindow', Object.keys(DELETE_WINDOWS) as DeleteWindow[]),
    retentionDays: c.int(o, 'retentionDays', 1, 3650),
    maxUserMessageChars: c.int(o, 'maxUserMessageChars', 100, 32_000),
  };
  if (Object.values(out).every((v) => v === undefined) && !c.errors.length) c.add('', 'required', 'Give at least one setting to change');
  c.done();
  return out;
}

// ------------------------------------------------------------------ internal bodies (the orchestrator)

export interface BeginInput {
  clientRequestId: string;
  kind: 'ask' | 'regenerate' | 'edit';
  /** An existing conversation id, or "new" to create one in the same step. */
  conversationId: string;
  newConversation?: { id: string; title?: string; datasetIds?: string[]; mode?: (typeof MODES)[number] };
  turnId?: string;
  userMessage?: { id: string; text: string };
  assistantMessageId: string;
  targetMessageId?: string;
}

/**
 * Checks a turn request's shape. The question's length is checked later against the tenant's own limit (it needs
 * the tenant's settings); only emptiness is checked here.
 */
export function parseBegin(body: unknown): BeginInput {
  const c = new Checker();
  const o = c.object(body, ['clientRequestId', 'kind', 'conversationId', 'newConversation', 'turnId', 'userMessage', 'assistantMessageId', 'targetMessageId'])!;
  const kind = c.oneOf(o, 'kind', ['ask', 'regenerate', 'edit'] as const, true);
  const input: BeginInput = {
    clientRequestId: c.uuid(o, 'clientRequestId', true)!,
    kind: kind!,
    conversationId: o.conversationId === 'new' ? 'new' : c.uuid(o, 'conversationId', true)!,
    assistantMessageId: c.uuid(o, 'assistantMessageId', true)!,
  };

  if (o.newConversation !== undefined) {
    const n = c.object(o.newConversation, ['id', 'title', 'datasetIds', 'mode'], 'newConversation');
    if (n) {
      input.newConversation = {
        id: c.uuid(n, 'id', true, 'newConversation/')!,
        title: c.string(n, 'title', { min: 1, max: MAX_TITLE, prefix: 'newConversation/' }),
        datasetIds: datasetIds(c, n, 'datasetIds', 'newConversation/'),
        mode: c.oneOf(n, 'mode', MODES, false, 'newConversation/'),
      };
    }
  }
  if (input.conversationId === 'new' && !input.newConversation) c.add('newConversation', 'required', 'Required when conversationId is "new"');
  if (input.conversationId !== 'new') c.absent(o, 'newConversation', 'Only with conversationId "new"');

  if (kind === 'ask' || kind === 'edit') {
    input.turnId = c.uuid(o, 'turnId', true);
    const u = o.userMessage === undefined ? (c.add('userMessage', 'required', 'Required'), undefined) : c.object(o.userMessage, ['id', 'text'], 'userMessage');
    if (u) {
      const id = c.uuid(u, 'id', true, 'userMessage/');
      const text = c.string(u, 'text', { required: true, prefix: 'userMessage/' });
      input.userMessage = { id: id!, text: text! };
    }
  } else {
    c.absent(o, 'turnId', 'A regenerated answer joins the turn of the answer it replaces');
    c.absent(o, 'userMessage', 'Regenerate asks no new question');
  }
  if (kind === 'regenerate' || kind === 'edit') {
    input.targetMessageId = c.uuid(o, 'targetMessageId', true);
    if (input.conversationId === 'new') c.add('conversationId', 'not_allowed', 'Regenerate and edit work on an existing conversation');
  } else {
    c.absent(o, 'targetMessageId', 'Only for regenerate and edit');
  }
  c.done();

  if (input.userMessage && input.userMessage.text.trim() === '') throw new Problem(400, 'EUR-CHAT-4001', 'The question is empty');
  const ids = [input.turnId, input.userMessage?.id, input.assistantMessageId].filter(Boolean);
  if (new Set(ids).size !== ids.length) throw invalid('turnId, userMessage.id and assistantMessageId must all be different');
  return input;
}

export interface FinalizeInput {
  status: 'completed' | 'failed' | 'cancelled';
  text: string;
  format: 'markdown' | 'plain';
  answerStatus: string | null;
  finishReason: string;
  errorCode: string | null;
  citations: Record<string, unknown>[];
  answerMeta: Record<string, unknown> | null;
}

const ANSWER_STATUSES = ['answered', 'no_answer', 'clarify', 'refused', 'handoff', 'action', 'unavailable'] as const;
const CITATION_FIELDS = ['marker', 'documentId', 'datasetId', 'chunkId', 'title', 'page', 'snippet'];
/** Answer details may hold these, and nothing else: never a prompt or retrieved text (R8). */
const META_FIELDS = ['modelClass', 'model', 'provider', 'usage', 'latencyMs', 'firstTokenMs', 'settingsVersion', 'assistantVersion', 'retrievedChunks'];

/** Which finish reasons fit which final status. The first is the default when none is given. */
const FINISH_REASONS: Record<FinalizeInput['status'], readonly string[]> = {
  completed: ['stop', 'length', 'no_answer'],
  failed: ['error'],
  cancelled: ['cancelled'],
};

export function parseFinalize(body: unknown): FinalizeInput {
  const c = new Checker();
  const o = c.object(body, ['status', 'text', 'format', 'answerStatus', 'finishReason', 'errorCode', 'citations', 'answerMeta'])!;
  const status = c.oneOf(o, 'status', ['completed', 'failed', 'cancelled'] as const, true);
  // A completed answer says something, even if it is "I could not find this"; a stopped or failed one may be empty.
  const text = c.string(o, 'text', { max: MAX_ANSWER_TEXT, min: status === 'completed' ? 1 : 0, required: status === 'completed' }) ?? '';
  const format = c.oneOf(o, 'format', ['markdown', 'plain'] as const) ?? 'markdown';
  let finishReason: string | undefined;
  if (o.finishReason !== undefined && typeof o.finishReason !== 'string') c.add('finishReason', 'type', 'Must be a string');
  else finishReason = o.finishReason as string | undefined;
  if (status) {
    const allowed = FINISH_REASONS[status];
    if (finishReason === undefined) finishReason = allowed[0];
    else if (!allowed.includes(finishReason)) c.add('finishReason', 'enum', `For status "${status}" it must be one of: ${allowed.join(', ')}`);
  }
  // What kind of answer it was only makes sense for a completed one. "no_answer" defaults to the same status.
  let answerStatus = c.oneOf(o, 'answerStatus', ANSWER_STATUSES) ?? null;
  if (status && status !== 'completed' && answerStatus !== null) c.add('answerStatus', 'not_allowed', 'Only for a completed answer');
  if (status === 'completed' && answerStatus === null) answerStatus = finishReason === 'no_answer' ? 'no_answer' : 'answered';
  const errorCode = c.string(o, 'errorCode') ?? null;
  if (errorCode !== null && !/^EUR-[A-Z]+-\d{4}$/.test(errorCode)) c.add('errorCode', 'pattern', 'Must be an EUR-<AREA>-nnnn code');
  if (status === 'failed' && errorCode === null) c.add('errorCode', 'required', 'A failed answer must say why');
  if (status !== 'failed' && errorCode !== null) c.add('errorCode', 'not_allowed', 'Only for a failed answer');

  const citations: Record<string, unknown>[] = [];
  if (o.citations !== undefined) {
    if (!Array.isArray(o.citations)) c.add('citations', 'type', 'Must be an array');
    else if (o.citations.length > MAX_CITATIONS) c.add('citations', 'too_long', `At most ${MAX_CITATIONS} items`);
    else
      o.citations.forEach((raw, i) => {
        const p = `citations/${i}/`;
        const x = c.object(raw, CITATION_FIELDS, `citations/${i}`);
        if (!x) return;
        c.uuid(x, 'documentId', true, p);
        c.uuid(x, 'datasetId', false, p);
        c.int(x, 'marker', 1, 1000, p);
        c.int(x, 'page', 1, 1_000_000, p);
        c.string(x, 'chunkId', { max: 200, prefix: p });
        c.string(x, 'title', { max: 300, prefix: p });
        c.string(x, 'snippet', { max: MAX_SNIPPET, prefix: p });
        citations.push(x);
      });
  }

  let answerMeta: Record<string, unknown> | null = null;
  if (o.answerMeta !== undefined && o.answerMeta !== null) {
    const m = c.object(o.answerMeta, META_FIELDS, 'answerMeta');
    if (m) {
      for (const k of ['modelClass', 'model', 'provider', 'settingsVersion', 'assistantVersion']) c.string(m, k, { max: 200, prefix: 'answerMeta/' });
      for (const k of ['latencyMs', 'firstTokenMs', 'retrievedChunks']) c.int(m, k, 0, 1_000_000_000, 'answerMeta/');
      if (m.usage !== undefined) {
        const u = c.object(m.usage, ['inputTokens', 'outputTokens'], 'answerMeta/usage');
        if (u) for (const k of ['inputTokens', 'outputTokens']) c.int(u, k, 0, 100_000_000, 'answerMeta/usage/');
      }
      if (Buffer.byteLength(JSON.stringify(m)) > MAX_ANSWER_META_BYTES) c.add('answerMeta', 'too_long', `At most ${MAX_ANSWER_META_BYTES} bytes`);
      answerMeta = m;
    }
  }
  c.done();
  return { status: status!, text, format, answerStatus, finishReason: finishReason!, errorCode, citations, answerMeta };
}
