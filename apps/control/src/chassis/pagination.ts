// Paging through long lists with a "cursor".
//
// A cursor says "continue after this item". It is more reliable than page numbers: if rows are added or
// removed while someone is paging, no row is skipped or shown twice. The cursor is signed, so a client
// cannot edit it to jump somewhere it should not.

import { createHmac, timingSafeEqual } from 'node:crypto';
import { invalid } from './problem';

export interface PageQuery {
  /** How many rows the client asked for. */
  limit: number;
  /** The row to continue after (its timestamp and id), or null for the first page. */
  after: { t: string; id: string } | null;
}

/**
 * Builds the opaque cursor text: the position, then a signature of it.
 * `kind` names the list ("datasets", "messages"...), so a cursor made for one list is useless on another.
 */
export function encodeCursor(secret: string, kind: string, t: string, id: string): string {
  const body = Buffer.from(JSON.stringify({ k: kind, t, id })).toString('base64url');
  const sig = createHmac('sha256', secret).update(body).digest('base64url');
  return `${body}.${sig}`;
}

/** Reads `limit` and `cursor` from a request. Throws a 400 problem if either is invalid or was tampered with. */
export function parsePage(secret: string, kind: string, limitRaw?: string, cursor?: string): PageQuery {
  let limit = 25;
  if (limitRaw !== undefined) {
    limit = Number(limitRaw);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) throw invalid('limit must be an integer from 1 to 100');
  }
  if (!cursor) return { limit, after: null };

  const [body, sig] = cursor.split('.');
  const expected = createHmac('sha256', secret).update(body ?? '').digest('base64url');
  // timingSafeEqual compares in constant time, so response timing reveals nothing about the real signature.
  const ok = !!sig && sig.length === expected.length && timingSafeEqual(Buffer.from(sig), Buffer.from(expected));
  if (!ok) throw invalid('cursor is not valid');
  try {
    const { k, t, id } = JSON.parse(Buffer.from(body, 'base64url').toString());
    if (k !== kind || typeof t !== 'string' || typeof id !== 'string') throw new Error();
    return { limit, after: { t, id } };
  } catch {
    // Same message for every failure, so a caller learns nothing about why it was rejected.
    throw invalid('cursor is not valid');
  }
}

/**
 * Cuts a query result into one page.
 * Ask the database for `limit + 1` rows: if the extra row exists there is a next page, and the extra row
 * itself is dropped from the response.
 */
export function pageOf<T extends Record<string, unknown>>(
  secret: string,
  kind: string,
  rows: T[],
  limit: number,
  key: (row: T) => { t: string; id: string },
): { items: T[]; page: { nextCursor: string | null; limit: number } } {
  const items = rows.slice(0, limit);
  const next = rows.length > limit ? key(items[items.length - 1]) : null;
  return { items, page: { nextCursor: next ? encodeCursor(secret, kind, next.t, next.id) : null, limit } };
}

/**
 * SQL that turns a timestamp column into text with microsecond precision.
 * A JavaScript Date only keeps milliseconds, so a cursor built from one could skip or repeat rows.
 */
export const ts = (col: string) => `to_char(${col} AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')`;
