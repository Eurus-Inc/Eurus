// Per-request context for LOGS: which request, which user, which tenant (review item M2, decision D-1a).
//
// Every request gets a request id at the very start (see bootstrap.ts). The id, and later the user and tenant the
// auth guard verified, are kept in AsyncLocalStorage ("ALS"): Node's way of carrying a value through all the async
// work of one request without passing it by hand. The logger below stamps them on every line, so a support engineer
// can follow one failing request through the logs.
//
// Important rule: this context is for logging ONLY. Authorization never reads it. The tenant used for data access
// still reaches repositories only as the TenantContext built by the auth guard from the token (hard rule). Nothing
// here is ever filled from a request header, except a well-formed request id.

import { AsyncLocalStorage } from 'node:async_hooks';
import { LoggerService } from '@nestjs/common';
import { LogLevel } from './config';
import { uuid7 } from './ids';

/** What is known about the current request. `userId` and `orgKey` are set by the auth guard after it verifies the token. */
export interface RequestContext {
  requestId: string;
  userId?: string;
  orgKey?: string;
}

const storage = new AsyncLocalStorage<RequestContext>();

/** The context of the request being handled, or undefined outside a request (start-up, timers). */
export const currentRequest = (): RequestContext | undefined => storage.getStore();

/** Runs `fn` with `ctx` as the current request context. */
export function runWithRequest<T>(ctx: RequestContext, fn: () => T): T {
  return storage.run(ctx, fn);
}

/**
 * A caller may send its own X-Request-Id (for example a gateway that already assigned one) so both systems log the
 * same id (decision D-1g). It is accepted only if it looks like an id: 8-128 letters, digits and . _ : -
 * Anything else is replaced by our own UUIDv7, so a caller cannot inject newlines or huge text into our logs.
 */
const SAFE_REQUEST_ID = /^[A-Za-z0-9._:-]{8,128}$/;

export function requestIdFrom(header: unknown): string {
  return typeof header === 'string' && SAFE_REQUEST_ID.test(header) ? header : uuid7();
}

const RANK: Record<LogLevel, number> = { debug: 10, info: 20, warn: 30, error: 40 };

/**
 * The app's logger. It writes one JSON object per line, which log tools can search by field.
 *
 * The field names follow the MBD (§5.9.10) and are the same in the AI plane (decision 0015, D-5n), so one log query
 * works for both apps: timestamp, level, service, version, env, region, scope, msg, plus request_id, tenant (the org
 * key, never a name) and user_id from the request context, plus `fields` the caller passes from ALLOWED_FIELDS only.
 * trace_id and span_id are added when tracing (OpenTelemetry) lands.
 *
 * The fields are a FIXED list (an allow-list). An unknown field is dropped. This stops a typo or a careless
 * `{ ...req.body }` from putting secrets or personal data into the logs.
 */
export const ALLOWED_FIELDS = ['method', 'path', 'status', 'duration_ms', 'ip', 'module', 'tenants_failed', 'event_id', 'consumer'] as const;
export type LogFields = Partial<Record<(typeof ALLOWED_FIELDS)[number], string | number>>;

/** Who is writing: stamped on every line so logs from several apps and environments can share one store. */
export interface LogSource {
  service: string;
  version: string;
  env: string;
  region: string;
}

const DEFAULT_SOURCE: LogSource = { service: 'eurus-control', version: '0.0.0', env: 'dev', region: 'local' };

export class AppLogger implements LoggerService {
  constructor(
    private readonly minLevel: LogLevel = 'info',
    /** Where lines go. Tests pass their own to capture output. */
    private readonly write: (line: string) => void = (line) => process.stdout.write(line + '\n'),
    private readonly source: LogSource = DEFAULT_SOURCE,
  ) {}

  /** Writes one line if `level` is at or above the minimum. */
  emit(level: LogLevel, scope: string | undefined, msg: string, fields: LogFields = {}): void {
    if (RANK[level] < RANK[this.minLevel]) return;
    const ctx = currentRequest();
    const line: Record<string, unknown> = { timestamp: new Date().toISOString(), level, ...this.source, scope, msg };
    if (ctx) {
      line.request_id = ctx.requestId;
      if (ctx.orgKey) line.tenant = ctx.orgKey;
      if (ctx.userId) line.user_id = ctx.userId;
    }
    for (const key of ALLOWED_FIELDS) if (fields[key] !== undefined) line[key] = fields[key];
    this.write(JSON.stringify(line));
  }

  // The five methods below let Nest (and every `new Logger('X')` in our code) write through this logger.
  // Nest passes the scope ("context") as the last string argument.
  log(message: unknown, ...rest: unknown[]): void {
    this.emit('info', scopeOf(rest), text(message));
  }
  error(message: unknown, ...rest: unknown[]): void {
    // Nest calls error(message, stack, scope). The stack is kept: it is the most useful thing in an error line.
    const stack = rest.length >= 2 && typeof rest[0] === 'string' ? rest[0] : message instanceof Error ? message.stack : undefined;
    this.emit('error', scopeOf(rest), stack ? `${text(message)}\n${stack}` : text(message));
  }
  warn(message: unknown, ...rest: unknown[]): void {
    this.emit('warn', scopeOf(rest), text(message));
  }
  debug(message: unknown, ...rest: unknown[]): void {
    this.emit('debug', scopeOf(rest), text(message));
  }
  verbose(message: unknown, ...rest: unknown[]): void {
    this.emit('debug', scopeOf(rest), text(message));
  }
}

const scopeOf = (rest: unknown[]): string | undefined => {
  const last = rest[rest.length - 1];
  return typeof last === 'string' ? last : undefined;
};

const text = (m: unknown): string => (m instanceof Error ? `${m.name}: ${m.message}` : typeof m === 'string' ? m : JSON.stringify(m));
