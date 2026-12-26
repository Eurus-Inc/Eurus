// Turns every error thrown while handling a request into the standard RFC 9457 "problem+json" response.

import { ArgumentsHost, Catch, ExceptionFilter, HttpException, HttpStatus, Logger } from '@nestjs/common';
import { STATUS_CODES } from 'node:http';
import { Problem, problemBody } from './problem';

/**
 * Code used when a plain HTTP error (not one of our Problems) comes through, chosen by its status.
 * Every value here must exist in contracts/errors.json; errors-registry.test.ts checks that.
 */
export const GENERIC_CODES: Readonly<Record<number, string>> = {
  400: 'EUR-API-0400',
  401: 'EUR-API-0401',
  403: 'EUR-API-0403',
  404: 'EUR-API-0404',
  409: 'EUR-API-0409',
  412: 'EUR-API-0412',
  413: 'EUR-API-0413',
  415: 'EUR-API-0415',
  422: 'EUR-API-0422',
  429: 'EUR-API-0429',
  503: 'EUR-API-0503',
  504: 'EUR-API-0504',
};

/** The code for anything we did not expect. */
export const UNEXPECTED_CODE = 'EUR-API-0500';

/**
 * Errors raised by the web server itself (Fastify), for example a request body over the size limit. They carry a
 * 4xx status and a code starting with FST_, and their messages are generic, so they are safe to show to the client.
 */
function serverClientError(e: unknown): { status: number; message: string } | undefined {
  const x = e as { statusCode?: unknown; code?: unknown; message?: unknown };
  if (typeof x?.code === 'string' && x.code.startsWith('FST_') && typeof x.statusCode === 'number' && x.statusCode >= 400 && x.statusCode < 500) {
    return { status: x.statusCode, message: String(x.message) };
  }
  return undefined;
}

/**
 * PostgreSQL's "could not get a lock within lock_timeout" (SQLSTATE 55P03, decision 0015, D-5m). The request was fine;
 * the row it needed was busy for longer than 3 s. That is "try again shortly" (503 with Retry-After), not a bug (500).
 */
export function lockTimeout(e: unknown): Problem | undefined {
  if ((e as { code?: unknown })?.code !== '55P03') return undefined;
  return new Problem(503, 'EUR-API-0503', 'The data is busy right now; try again shortly', undefined, 1);
}

/** Catches every error in the app and answers in the standard RFC 9457 "problem+json" format. */
@Catch()
export class ProblemFilter implements ExceptionFilter {
  private readonly log = new Logger('ProblemFilter');

  catch(caught: unknown, host: ArgumentsHost): void {
    const busy = lockTimeout(caught);
    if (busy) this.log.warn('a statement gave up waiting for a lock (lock_timeout); answered 503');
    const exception: unknown = busy ?? caught;
    const http = host.switchToHttp();
    const reply = http.getResponse();
    const request = http.getRequest();

    const fromServer = serverClientError(exception);
    const status =
      exception instanceof HttpException ? exception.getStatus() : (fromServer?.status ?? HttpStatus.INTERNAL_SERVER_ERROR);
    // An error we did not expect may contain internals (a connection string, a file path).
    // Log it for us (with the request id, user and tenant, see request-context.ts), but tell the client nothing
    // beyond "Unexpected error".
    const detail = exception instanceof HttpException ? exception.message : (fromServer?.message ?? 'Unexpected error');
    if (!(exception instanceof HttpException) && !fromServer) this.log.error(exception);

    const code = exception instanceof Problem ? exception.code : (GENERIC_CODES[status] ?? UNEXPECTED_CODE);
    const retryAfterSeconds = exception instanceof Problem ? exception.retryAfterSeconds : undefined;
    // Retry-After tells clients and load balancers when to try again, so a short outage is not hammered.
    if (retryAfterSeconds !== undefined) reply.header('retry-after', String(retryAfterSeconds));
    reply
      .status(status)
      .header('content-type', 'application/problem+json')
      .send(
        problemBody({
          status,
          title: STATUS_CODES[status] ?? 'Error',
          code,
          detail,
          instance: request.url,
          // Fastify's request id, set at the start of the request (bootstrap.ts). Always present for real requests.
          requestId: request.id,
          errors: exception instanceof Problem ? exception.errors : undefined,
          retryAfterSeconds,
          extensions: exception instanceof Problem ? exception.extensions : undefined,
        }),
      );
  }
}
