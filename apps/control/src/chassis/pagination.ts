import { createHmac, timingSafeEqual } from 'node:crypto';
import { invalid } from './problem';

export interface PageQuery {
  limit: number;
  after: { t: string; id: string } | null;
}

/** Opaque, HMAC-signed cursor over (timestamp, id). */
export function encodeCursor(secret: string, kind: string, t: string, id: string): string {
  const body = Buffer.from(JSON.stringify({ k: kind, t, id })).toString('base64url');
  const sig = createHmac('sha256', secret).update(body).digest('base64url');
  return `${body}.${sig}`;
}

/** `kind` names the list ("datasets", "messages", ...): a cursor from another list is rejected with 400. */
export function parsePage(secret: string, kind: string, limitRaw?: string, cursor?: string): PageQuery {
  let limit = 25;
  if (limitRaw !== undefined) {
    limit = Number(limitRaw);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) throw invalid('limit must be an integer from 1 to 100');
  }
  if (!cursor) return { limit, after: null };
  const [body, sig] = cursor.split('.');
  const expected = createHmac('sha256', secret).update(body ?? '').digest('base64url');
  const ok = !!sig && sig.length === expected.length && timingSafeEqual(Buffer.from(sig), Buffer.from(expected));
  if (!ok) throw invalid('cursor is not valid');
  try {
    const { k, t, id } = JSON.parse(Buffer.from(body, 'base64url').toString());
    if (k !== kind || typeof t !== 'string' || typeof id !== 'string') throw new Error();
    return { limit, after: { t, id } };
  } catch {
    throw invalid('cursor is not valid');
  }
}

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

/** SQL expression giving a timestamp as microsecond-precision text, so cursors never lose precision. */
export const ts = (col: string) => `to_char(${col} AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')`;
