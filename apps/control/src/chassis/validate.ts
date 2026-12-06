// Checking the JSON a client sends.
//
// Each endpoint describes its body as a small table of fields. We reject anything unexpected instead of
// ignoring it, and we report every problem at once so the client can fix them in one go.

import { invalid, Problem } from './problem';
import { isUuid } from './ids';

/** Rules for one field of a request body. `min` and `max` count characters for strings and items for arrays. */
export interface Field {
  type: 'string' | 'uuidArray' | 'object';
  required?: boolean;
  min?: number;
  max?: number;
  /** For strings: the whole text must match this. */
  pattern?: RegExp;
}

/**
 * Checks `body` against `fields` and returns it typed as T. Throws a 400 problem listing every error,
 * each with a `pointer` to the field (for example "/name") and a short machine-readable `code`.
 */
export function parseObject<T>(body: unknown, fields: Record<string, Field>): T {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) throw invalid('Body must be a JSON object');
  const errors: NonNullable<Problem['errors']> = [];
  const input = body as Record<string, unknown>;

  // A field we do not know about is almost always a typo or an attempt to set something it should not.
  for (const key of Object.keys(input)) {
    if (!(key in fields)) errors.push({ pointer: `/${key}`, code: 'unknown_field', message: 'Unknown field' });
  }

  for (const [key, f] of Object.entries(fields)) {
    const v = input[key];
    if (v === undefined) {
      if (f.required) errors.push({ pointer: `/${key}`, code: 'required', message: 'Required' });
      continue;
    }
    if (f.type === 'string') {
      if (typeof v !== 'string') errors.push({ pointer: `/${key}`, code: 'type', message: 'Must be a string' });
      else if (f.min !== undefined && v.length < f.min) errors.push({ pointer: `/${key}`, code: 'too_short', message: `At least ${f.min} characters` });
      else if (f.max !== undefined && v.length > f.max) errors.push({ pointer: `/${key}`, code: 'too_long', message: `At most ${f.max} characters` });
      else if (f.pattern && !f.pattern.test(v)) errors.push({ pointer: `/${key}`, code: 'pattern', message: 'Wrong format' });
    } else if (f.type === 'object') {
      if (typeof v !== 'object' || v === null || Array.isArray(v)) errors.push({ pointer: `/${key}`, code: 'type', message: 'Must be an object' });
    } else {
      if (!Array.isArray(v) || !v.every(isUuid)) errors.push({ pointer: `/${key}`, code: 'type', message: 'Must be an array of UUIDs' });
      else if (f.min !== undefined && v.length < f.min) errors.push({ pointer: `/${key}`, code: 'too_short', message: `At least ${f.min} items` });
      else if (f.max !== undefined && v.length > f.max) errors.push({ pointer: `/${key}`, code: 'too_long', message: `At most ${f.max} items` });
    }
  }
  if (errors.length) throw invalid('Request validation failed', errors);
  return input as T;
}

/** For ids taken from the URL: returns the value if it is a UUID, otherwise throws a 400 problem. */
export function requireUuid(value: string, what: string): string {
  if (!isUuid(value)) throw invalid(`${what} must be a UUID`);
  return value;
}
