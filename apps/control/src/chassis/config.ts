import { readFileSync } from 'node:fs';

export interface Config {
  postgresUrl: string;
  oidcIssuer: string;
  audience: string;
  jwksUrl?: string;
  jwtPublicKeyPem?: string;
  objectDir: string;
  cursorSecret: string;
  outboxPollMs: number;
  maxUploadBytes: number;
}

/** Reads settings from the environment each time it is called, so tests can set them first. */
export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  const keyFile = env.EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE;
  if (env.NODE_ENV === 'production') {
    for (const name of ['EURUS_CONTROL_CURSOR_SECRET', 'EURUS_PLATFORM_POSTGRES_URL']) {
      if (!env[name]) throw new Error(`${name} must be set in production`);
    }
  }
  return {
    postgresUrl: env.EURUS_PLATFORM_POSTGRES_URL ?? 'postgresql://eurus:eurus@localhost:5432/eurus',
    oidcIssuer: env.EURUS_PLATFORM_OIDC_ISSUER ?? 'http://localhost:8081/realms/eurus-dev',
    audience: env.EURUS_PLATFORM_AUDIENCE ?? 'eurus-api',
    jwksUrl: env.EURUS_PLATFORM_OIDC_JWKS_URL,
    jwtPublicKeyPem: env.EURUS_PLATFORM_JWT_PUBLIC_KEY ?? (keyFile ? readFileSync(keyFile, 'utf8') : undefined),
    objectDir: env.EURUS_PLATFORM_OBJECT_DIR ?? '.data/objects',
    cursorSecret: env.EURUS_CONTROL_CURSOR_SECRET ?? 'dev-only-cursor-secret',
    outboxPollMs: Number(env.EURUS_CONTROL_OUTBOX_POLL_MS ?? 1000),
    maxUploadBytes: Number(env.EURUS_CONTROL_MAX_UPLOAD_BYTES ?? 20 * 1024 * 1024),
  };
}

export const CONFIG = Symbol('CONFIG');
