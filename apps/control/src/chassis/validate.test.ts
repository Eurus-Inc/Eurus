// Tests for validate.ts: what a good request body looks like, and each way a body can be wrong.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { uuid7 } from './ids';
import { Problem } from './problem';
import { parseObject, requireUuid } from './validate';

const fields = {
  name: { type: 'string', required: true, min: 2, max: 5 },
  code: { type: 'string', pattern: /^[a-z]+$/ },
  ids: { type: 'uuidArray', min: 1, max: 2 },
  meta: { type: 'object' },
} as const;

function problemOf(fn: () => unknown): Problem {
  try {
    fn();
  } catch (e) {
    assert.ok(e instanceof Problem, 'expected a Problem');
    return e;
  }
  assert.fail('expected a Problem to be thrown');
}

test('a valid body passes through unchanged', () => {
  const body = { name: 'abc', code: 'xy', ids: [uuid7()], meta: { a: 1 } };
  assert.deepEqual(parseObject(body, fields), body);
});

test('unknown fields are rejected with a pointer', () => {
  const p = problemOf(() => parseObject({ name: 'abc', extra: 1 }, fields));
  assert.equal(p.getStatus(), 400);
  assert.equal(p.code, 'EUR-API-0400');
  assert.deepEqual(p.errors, [{ pointer: '/extra', code: 'unknown_field', message: 'Unknown field' }]);
});

test('missing, wrong type, too short, too long and bad format are each reported', () => {
  assert.equal(problemOf(() => parseObject({}, fields)).errors?.[0].code, 'required');
  assert.equal(problemOf(() => parseObject({ name: 7 }, fields)).errors?.[0].code, 'type');
  assert.equal(problemOf(() => parseObject({ name: 'a' }, fields)).errors?.[0].code, 'too_short');
  assert.equal(problemOf(() => parseObject({ name: 'abcdef' }, fields)).errors?.[0].code, 'too_long');
  assert.equal(problemOf(() => parseObject({ name: 'abc', code: 'A1' }, fields)).errors?.[0].code, 'pattern');
  assert.equal(problemOf(() => parseObject({ name: 'abc', meta: [] }, fields)).errors?.[0].code, 'type');
});

test('uuid arrays check the items and the length', () => {
  assert.equal(problemOf(() => parseObject({ name: 'abc', ids: ['x'] }, fields)).errors?.[0].code, 'type');
  assert.equal(problemOf(() => parseObject({ name: 'abc', ids: [] }, fields)).errors?.[0].code, 'too_short');
  assert.equal(problemOf(() => parseObject({ name: 'abc', ids: [uuid7(), uuid7(), uuid7()] }, fields)).errors?.[0].code, 'too_long');
});

test('a body that is not an object is rejected', () => {
  for (const body of [null, [], 'text', 3]) assert.equal(problemOf(() => parseObject(body, fields)).getStatus(), 400);
});

test('all errors are collected, not only the first', () => {
  const p = problemOf(() => parseObject({ extra: 1, code: 'A' }, fields));
  assert.deepEqual(p.errors?.map((e) => e.code).sort(), ['pattern', 'required', 'unknown_field']);
});

test('requireUuid accepts a UUID and rejects other text with 400', () => {
  const id = uuid7();
  assert.equal(requireUuid(id, 'id'), id);
  assert.equal(problemOf(() => requireUuid('nope', 'id')).getStatus(), 400);
});
