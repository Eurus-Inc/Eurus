import { readFileSync } from 'node:fs';

// Settings that differ between a laptop, a test run and production. They come from environment variables.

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
}

/**
 * Reads the settings from the environment each time it is called (so a test can set variables first).
 * Local defaults make `npm test` work on a laptop; production must set its own values or start-up fails.
 */
export function loadConfig(env: NodeJS.ProcessEnv = process.env): Config {
  if (env.NODE_ENV === 'production') {
    // Refuse to run with a development default in production.
    for (const name of ['EURUS_CONTROL_CURSOR_SECRET', 'EURUS_PLATFORM_POSTGRES_URL', 'EURUS_PLATFORM_OIDC_ISSUER']) {
      if (!env[name]) throw new Error(`${name} must be set in production`);
    }
    // Without a way to verify signatures, every request would be refused. Better to fail at start-up.
    if (!env.EURUS_PLATFORM_OIDC_JWKS_URL && !env.EURUS_PLATFORM_JWT_PUBLIC_KEY && !env.EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE) {
      throw new Error('EURUS_PLATFORM_OIDC_JWKS_URL (or a public key) must be set in production');
    }
  }
  const keyFile = env.EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE;
  return {
    postgresUrl: env.EURUS_PLATFORM_POSTGRES_URL ?? 'postgresql://eurus:eurus@localhost:5432/eurus',
    cursorSecret: env.EURUS_CONTROL_CURSOR_SECRET ?? 'dev-only-cursor-secret',
    oidcIssuer: env.EURUS_PLATFORM_OIDC_ISSUER ?? 'http://dev-issuer',
    audience: env.EURUS_PLATFORM_AUDIENCE ?? 'eurus-api',
    jwksUrl: env.EURUS_PLATFORM_OIDC_JWKS_URL,
    jwtPublicKeyPem: env.EURUS_PLATFORM_JWT_PUBLIC_KEY ?? (keyFile ? readFileSync(keyFile, 'utf8') : undefined),
  };
}

/** Injection token: lets any class ask Nest for the Config with @Inject(CONFIG). */
export const CONFIG = Symbol('CONFIG');
