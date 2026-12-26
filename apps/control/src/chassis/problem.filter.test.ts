// Tests for problem.filter.ts. A fake "reply" records what the filter sends, so no server is needed.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { BadRequestException, NotFoundException } from '@nestjs/common';
import { Problem, notFound } from './problem';
import { ProblemFilter } from './problem.filter';

function render(exception: unknown) {
  const out: { status?: number; headers: Record<string, string>; body?: Record<string, unknown> } = { headers: {} };
  const reply = {
    status(s: number) { out.status = s; return reply; },
    header(k: string, v: string) { out.headers[k] = v; return reply; },
    send(b: Record<string, unknown>) { out.body = b; return reply; },
  };
  const host = {
    switchToHttp: () => ({ getResponse: () => reply, getRequest: () => ({ url: '/api/v1/x', id: 'r-1', headers: {} }) }),
  };
  new ProblemFilter().catch(exception, host as never);
  return out;
}

test('a Problem keeps its own code, detail and field errors', () => {
  const r = render(new Problem(400, 'EUR-API-0400', 'bad', [{ pointer: '/a', code: 'required', message: 'Required' }]));
  assert.equal(r.status, 400);
  assert.equal(r.headers['content-type'], 'application/problem+json');
  assert.equal(r.body?.code, 'EUR-API-0400');
  assert.equal(r.body?.detail, 'bad');
  assert.equal(r.body?.instance, '/api/v1/x');
  assert.equal(r.body?.requestId, 'r-1');
  assert.equal(r.body?.type, 'urn:eurus:error:EUR-API-0400');
  assert.deepEqual(r.body?.errors, [{ pointer: '/a', code: 'required', message: 'Required' }]);
});

test('a domain code at 1000 or above is kept', () => {
  const r = render(notFound('EUR-DATA-1004', 'Dataset'));
  assert.equal(r.status, 404);
  assert.equal(r.body?.code, 'EUR-DATA-1004');
  assert.equal(r.body?.detail, 'Dataset not found');
  assert.equal('errors' in (r.body ?? {}), false);
});

test('plain Nest exceptions map to the generic code for their status', () => {
  assert.equal(render(new NotFoundException()).body?.code, 'EUR-API-0404');
  assert.equal(render(new BadRequestException()).body?.code, 'EUR-API-0400');
  assert.equal(render(new NotFoundException()).body?.title, 'Not Found');
});

test('an unexpected error is a 500 and does not leak its message', () => {
  const original = console.error;
  console.error = () => undefined;
  try {
    const r = render(new Error('password=hunter2 in connection string'));
    assert.equal(r.status, 500);
    assert.equal(r.body?.code, 'EUR-API-0500');
    assert.equal(r.body?.detail, 'Unexpected error');
    assert.ok(!JSON.stringify(r.body).includes('hunter2'));
  } finally {
    console.error = original;
  }
});

test('a client error raised by the web server keeps its status; a look-alike without the FST_ code does not', () => {
  const tooBig = Object.assign(new Error('Request body is too large'), { code: 'FST_ERR_CTP_BODY_TOO_LARGE', statusCode: 413 });
  const r = render(tooBig);
  assert.equal(r.status, 413);
  assert.equal(r.body?.code, 'EUR-API-0413');
  const original = console.error;
  console.error = () => undefined;
  try {
    const lookAlike = Object.assign(new Error('secret'), { statusCode: 413 });
    assert.equal(render(lookAlike).status, 500, 'only Fastify-coded errors are trusted');
  } finally {
    console.error = original;
  }
});

test('a statement that gave up on a lock (lock_timeout, SQLSTATE 55P03) is 503 with Retry-After, not 500', () => {
  const pgError = Object.assign(new Error('canceling statement due to lock timeout'), { code: '55P03' });
  const r = render(pgError);
  assert.equal(r.status, 503);
  assert.equal(r.body?.code, 'EUR-API-0503');
  assert.equal(r.headers['retry-after'], '1');
  assert.equal(r.body?.retryable, true);
  assert.doesNotMatch(String(r.body?.detail), /lock timeout/, 'the database text is not shown to the client');
  // Any other database error stays an unexpected 500.
  assert.equal(render(Object.assign(new Error('boom'), { code: '23505' })).status, 500);
});
