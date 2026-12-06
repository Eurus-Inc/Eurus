// Identifiers for new records.

import { randomBytes } from 'node:crypto';

/**
 * Makes a UUIDv7: the first 48 bits are the creation time in milliseconds, the rest is random.
 * Ids made later sort after ids made earlier, which keeps database indexes compact and makes
 * "newest first" lists cheap. The two bit-fiddling lines below stamp the version (7) and the UUID variant.
 */
export function uuid7(now: number = Date.now()): string {
  const b = randomBytes(16);
  b.writeUIntBE(now, 0, 6);
  b[6] = (b[6] & 0x0f) | 0x70;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = b.toString('hex');
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/** True if the value is text in UUID form (any version 1-8). */
export function isUuid(value: unknown): value is string {
  return typeof value === 'string' && UUID.test(value);
}
