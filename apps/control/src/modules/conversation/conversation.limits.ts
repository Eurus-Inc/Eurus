// The fixed numbers of the conversation store, in one place.
//
// Values a tenant may change (delete window, retention, question length) live in the tenant's `conversation_settings`
// row instead; the defaults for those are here too. Everything else is fixed for the pilot. The database repeats the
// most important limits as CHECK constraints, so a bug in this code still cannot store an oversized or invalid row.

/** Answer variants per turn: the first answer plus retries and regenerations together (owner decision: 3, not 5). */
export const MAX_VARIANTS = 3;

/** Turns per conversation. Every edit version counts as a turn, so there is no separate edit limit. */
export const MAX_TURNS = 500;

/**
 * How long an answer may go without a heartbeat before it counts as abandoned. The orchestrator renews it every
 * 20 s, so one or two lost heartbeats do not kill a healthy answer, while a crashed one frees its conversation within
 * a minute (rule R10).
 */
export const LEASE_SECONDS = 60;

/** A question after this much silence starts a new session (MBD ADR-355). Used for analytics only. */
export const SESSION_IDLE_MINUTES = 15;

/** Hard ceilings, also enforced by the database. A tenant's question limit can never exceed the first. */
export const MAX_USER_TEXT = 32_000;
export const MAX_ANSWER_TEXT = 64_000;
export const MAX_CITATIONS = 50;
export const MAX_SNIPPET = 500;
export const MAX_ANSWER_META_BYTES = 65_536;
export const MAX_TITLE = 120;
/** The automatic title is the start of the first question, until step 14 writes a real one (decision D-4s). */
export const PROVISIONAL_TITLE = 60;
export const MAX_DATASETS = 20;
export const MAX_FEEDBACK_COMMENT = 2_000;

/** The delete windows the owner chose: how long a deleted conversation is kept before it is removed for good. */
export const DELETE_WINDOWS = { '24h': '24 hours', '7d': '7 days', '30d': '30 days', '90d': '90 days' } as const;
export type DeleteWindow = keyof typeof DELETE_WINDOWS;

/** What a tenant gets before an admin changes anything. */
export const DEFAULT_SETTINGS = { deleteWindow: '30d' as DeleteWindow, retentionDays: 90, maxUserMessageChars: 4_000 };

/** Reasons a user can give with a thumbs-down (or up). A fixed list, so analytics can count them (decision D-4y). */
export const FEEDBACK_REASONS = ['inaccurate', 'incomplete', 'not_relevant', 'outdated', 'wrong_citation', 'harmful', 'other'] as const;

/** The channel the Stop signal is sent on (PostgreSQL NOTIFY). Step 9's orchestrator listens on it. */
export const CANCEL_CHANNEL = 'eurus_turn_cancel';
