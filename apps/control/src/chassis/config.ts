import { readFileSync } from 'node:fs';

// Settings that differ between a laptop, a test run and production. They come from environment variables.
//
// The rule is "strict unless told otherwise" (decision D-1o). Every required value must be set and pass its check,
// or start-up fails with ONE error that lists every problem. Development defaults (a local database, a dev signing
// secret) are used only when EURUS_DEV_DEFAULTS=1 is set, which the Makefile and the test scripts do. Without that
// switch a forgotten variable stops the app instead of silently running a production box on laptop settings,
// which is the most common way such systems "fail open".

export interface Config {
  /** Where the platform database is. */
  postgresUrl: string;
  /** Secret used to sign paging cursors (see pagination.ts). */
  cursorSecret: string;
  /** Who must have signed a token (the `iss` claim). */
  oidcIssuer: string;
  /** Who a token must be meant for (the `aud` claim). */
  audience: string;
  /** Where to fetch the sign-in provider's public keys (Clerk, Keycloak...). Preferred when set. */
  jwksUrl?: string;
  /** A single public key in PEM text, for local work and tests. Used only if there is no jwksUrl. */
  jwtPublicKeyPem?: string;
  /**
   * A token older than this (by its `iat`) is refused, whatever its `exp` says (decision D-2g). It bounds how long a
   * stolen token works even if the provider issued it with a long lifetime. Step 12 lowers it to 15 minutes.
   */
  maxTokenAgeSeconds: number;
  /** Folder where the local-disk object store keeps uploaded files. */
  objectDir: string;
  /** How often (milliseconds) the outbox looks for new events. */
  outboxPollMs: number;
  /** Largest upload accepted, in bytes. Bigger requests are refused before the body is read in full. */
  maxUploadBytes: number;
  /** Events every consumer has applied are deleted after this many days (decision D-3n). */
  outboxRetentionDays: number;
  /** Per-tenant storage limits, counted inside the upload transaction (decision D-3k). */
  tenantLimits: { maxDocuments: number; maxBytes: number };
  /** Stuck-document sweeper (decision D-3o): a document `indexing` longer than this is retried or failed. */
  indexingTimeoutMinutes: number;
  /** How many indexing attempts a document gets before it is marked failed. */
  maxIndexingAttempts: number;
  /** Database limits (decision D-1k). Each one stops a stuck query or a forgotten transaction from holding a connection forever. */
  db: {
    /** Most connections this process opens to PostgreSQL. */
    poolMax: number;
    /** A single SQL statement is cancelled after this long. Migrations switch it off for themselves. */
    statementTimeoutMs: number;
    /** A transaction that sits open doing nothing is ended by PostgreSQL after this long. */
    idleInTransactionTimeoutMs: number;
    /** How long to wait for a free connection (or a new one) before giving up. */
    connectTimeoutMs: number;
    /**
     * A statement that waits longer than this for a lock gives up (MBD §5.9.5 Table C, decision 0015, D-5m), and the
     * caller gets 503 "try again" instead of a request that piles up behind a long lock. Migrations raise it for
     * themselves.
     */
    lockTimeoutMs: number;
  };
  /** How long in-flight requests may run after a shutdown signal before the process is forced to exit (D-1h). */
  shutdownGraceMs: number;
  /**
   * Addresses of the load balancers or proxies in front of the app (D-1p). Only requests arriving from these may set
   * X-Forwarded-For, so the client address in logs (and later rate limits and audit) is the real caller.
   * Empty means "trust nobody": the address is the one the connection came from.
   */
  trustedProxies: string[];
  /** Lowest log level that is printed: debug, info, warn or error. */
  logLevel: LogLevel;
  /** Which environment this is (dev, civic, prod...). Stamped on every log line (MBD §5.9.10, decision 0015). */
  environment: string;
  /** Where it runs. Stamped on every log line. */
  region: string;
  /** The release that is running (the image tag). Stamped on every log line. */
  version: string;
}

export type LogLevel = 'debug' | 'info' | 'warn' | 'error';
const LOG_LEVELS: readonly LogLevel[] = ['debug', 'info', 'warn', 'error'];

/** Values used only with EURUS_DEV_DEFAULTS=1. Production refuses every one of them, even if set on purpose. */
const DEV = {
  postgresUrl: 'postgresql://eurus:eurus@localhost:5432/eurus',
  cursorSecret: 'dev-only-cursor-secret-do-not-use-in-production',
  oidcIssuer: 'http://dev-issuer',
};

/** A signing secret shorter than this can be guessed by brute force. 32 characters of random text is about 190 bits. */
export const MIN_SECRET_LENGTH = 32;

/**
 * Reads and checks the settings. Called each time (not cached) so a test can set variables first.
 * Throws one Error that lists every problem found, so an operator fixes them all in one go.
 */
export function loadConfig(env: NodeJS.ProcessEnv = process.env): Readonly<Config> {
  const problems: string[] = [];
  const devDefaults = env.EURUS_DEV_DEFAULTS === '1';
  // A production image must never run on laptop settings, even if someone sets the switch by mistake.
  if (devDefaults && env.NODE_ENV === 'production') problems.push('EURUS_DEV_DEFAULTS=1 is not allowed when NODE_ENV=production');

  /** A required text value: its development default is used only in dev mode. */
  const required = (name: string, devValue: string): string => {
    const v = env[name];
    if (v) return v;
    if (devDefaults) return devValue;
    problems.push(`${name} must be set (or set EURUS_DEV_DEFAULTS=1 on a developer machine)`);
    return '';
  };

  /** A whole number within limits. `Number('abc')` would silently give NaN, so every value is checked. */
  const int = (name: string, fallback: number, min: number, max: number): number => {
    const raw = env[name];
    if (raw === undefined || raw === '') return fallback;
    const n = Number(raw);
    if (!Number.isInteger(n) || n < min || n > max) {
      problems.push(`${name} must be a whole number from ${min} to ${max} (got "${raw}")`);
      return fallback;
    }
    return n;
  };

  const postgresUrl = required('EURUS_PLATFORM_POSTGRES_URL', DEV.postgresUrl);
  const cursorSecret = required('EURUS_CONTROL_CURSOR_SECRET', DEV.cursorSecret);
  const oidcIssuer = required('EURUS_PLATFORM_OIDC_ISSUER', DEV.oidcIssuer);

  // A secret that exists but is weak or is the published development value protects nothing.
  if (env.EURUS_CONTROL_CURSOR_SECRET !== undefined && env.EURUS_CONTROL_CURSOR_SECRET.length < MIN_SECRET_LENGTH) {
    problems.push(`EURUS_CONTROL_CURSOR_SECRET must be at least ${MIN_SECRET_LENGTH} characters`);
  }
  if (!devDefaults && cursorSecret === DEV.cursorSecret) problems.push('EURUS_CONTROL_CURSOR_SECRET must not be the development value');
  if (!devDefaults && postgresUrl === DEV.postgresUrl) problems.push('EURUS_PLATFORM_POSTGRES_URL must not be the development value');

  const keyFile = env.EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE;
  let jwtPublicKeyPem = env.EURUS_PLATFORM_JWT_PUBLIC_KEY;
  if (!jwtPublicKeyPem && keyFile) {
    try {
      jwtPublicKeyPem = readFileSync(keyFile, 'utf8');
    } catch {
      problems.push(`EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE cannot be read: ${keyFile}`);
    }
  }
  // Without a way to verify signatures every request would be refused, so fail at start-up instead. In dev mode a
  // missing key is allowed: the app starts and answers 503 to signed requests until a key is configured.
  if (!devDefaults && !env.EURUS_PLATFORM_OIDC_JWKS_URL && !jwtPublicKeyPem) {
    problems.push('EURUS_PLATFORM_OIDC_JWKS_URL (or EURUS_PLATFORM_JWT_PUBLIC_KEY / _FILE) must be set');
  }

  const logLevel = (env.EURUS_CONTROL_LOG_LEVEL ?? 'info') as LogLevel;
  if (!LOG_LEVELS.includes(logLevel)) problems.push(`EURUS_CONTROL_LOG_LEVEL must be one of ${LOG_LEVELS.join(', ')}`);

  const config: Config = {
    postgresUrl,
    cursorSecret,
    oidcIssuer,
    audience: env.EURUS_PLATFORM_AUDIENCE ?? 'eurus-api',
    jwksUrl: env.EURUS_PLATFORM_OIDC_JWKS_URL,
    jwtPublicKeyPem,
    maxTokenAgeSeconds: int('EURUS_PLATFORM_MAX_TOKEN_AGE_SECONDS', 3600, 60, 86_400),
    objectDir: env.EURUS_PLATFORM_OBJECT_DIR ?? '.data/objects',
    outboxPollMs: int('EURUS_CONTROL_OUTBOX_POLL_MS', 1000, 50, 600_000),
    maxUploadBytes: int('EURUS_CONTROL_MAX_UPLOAD_BYTES', 20 * 1024 * 1024, 1, 1024 * 1024 * 1024),
    outboxRetentionDays: int('EURUS_CONTROL_OUTBOX_RETENTION_DAYS', 14, 1, 3650),
    tenantLimits: {
      maxDocuments: int('EURUS_CONTROL_TENANT_MAX_DOCUMENTS', 1000, 1, 10_000_000),
      maxBytes: int('EURUS_CONTROL_TENANT_MAX_BYTES', 1024 * 1024 * 1024, 1, Number.MAX_SAFE_INTEGER),
    },
    indexingTimeoutMinutes: int('EURUS_CONTROL_INDEXING_TIMEOUT_MINUTES', 30, 1, 24 * 60),
    maxIndexingAttempts: int('EURUS_CONTROL_MAX_INDEXING_ATTEMPTS', 3, 1, 20),
    db: {
      poolMax: int('EURUS_CONTROL_DB_POOL_MAX', 20, 1, 500),
      statementTimeoutMs: int('EURUS_CONTROL_DB_STATEMENT_TIMEOUT_MS', 15_000, 100, 3_600_000),
      idleInTransactionTimeoutMs: int('EURUS_CONTROL_DB_IDLE_IN_TX_TIMEOUT_MS', 30_000, 100, 3_600_000),
      connectTimeoutMs: int('EURUS_CONTROL_DB_CONNECT_TIMEOUT_MS', 5_000, 100, 120_000),
      lockTimeoutMs: int('EURUS_CONTROL_DB_LOCK_TIMEOUT_MS', 3_000, 100, 600_000),
    },
    shutdownGraceMs: int('EURUS_CONTROL_SHUTDOWN_GRACE_MS', 25_000, 0, 600_000),
    trustedProxies: (env.EURUS_CONTROL_TRUSTED_PROXIES ?? '')
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean),
    logLevel,
    environment: required('EURUS_PLATFORM_ENVIRONMENT', 'dev'),
    region: env.EURUS_PLATFORM_REGION || 'local',
    version: env.EURUS_PLATFORM_VERSION || '0.0.0',
  };

  if (problems.length) throw new Error(`Invalid configuration:\n  - ${problems.join('\n  - ')}`);
  // Frozen, so no code can change a setting after start-up (a change would apply to some requests and not others).
  Object.freeze(config.db);
  Object.freeze(config.tenantLimits);
  Object.freeze(config.trustedProxies);
  return Object.freeze(config);
}

/** Injection token: lets any class ask Nest for the Config with @Inject(CONFIG). */
export const CONFIG = Symbol('CONFIG');
