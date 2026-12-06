#!/usr/bin/env node
// Development tokens. Stands in for the sign-in provider (Clerk, later) until step 12; the apps validate these tokens through the
// same code path they will use in production (signature, issuer, audience, expiry, tenant claims).
//
//   node tools/dev-token.mjs --tid acme --oid <orgId> --roles OrgAdmin --sub <userId>
//   node tools/dev-token.mjs --platform          # a PlatformAdmin token (no tenant)
//
// A key pair is created on first use in .dev-keys/ (git-ignored). Point the apps at it with:
//   EURUS_PLATFORM_JWT_PUBLIC_KEY_FILE=.dev-keys/public.pem   EURUS_PLATFORM_OIDC_ISSUER=http://dev-issuer
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { exportPKCS8, exportSPKI, generateKeyPair, importPKCS8, SignJWT } from 'jose';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
export const KEY_DIR = join(root, '.dev-keys');
export const ISSUER = 'http://dev-issuer';

export async function ensureKeys() {
  const priv = join(KEY_DIR, 'private.pem');
  const pub = join(KEY_DIR, 'public.pem');
  if (!existsSync(priv)) {
    mkdirSync(KEY_DIR, { recursive: true });
    const { publicKey, privateKey } = await generateKeyPair('ES256', { extractable: true });
    writeFileSync(priv, await exportPKCS8(privateKey), { mode: 0o600 });
    writeFileSync(pub, await exportSPKI(publicKey));
  }
  return { privateKeyFile: priv, publicKeyFile: pub };
}

export async function mintToken({ tid, oid, roles = ['User'], sub = crypto.randomUUID(), ttl = '1h' }) {
  const { privateKeyFile } = await ensureKeys();
  const key = await importPKCS8(readFileSync(privateKeyFile, 'utf8'), 'ES256');
  return new SignJWT({ 'eurus.tid': tid, ...(oid ? { 'eurus.oid': oid } : {}), 'eurus.roles': roles, 'eurus.ctx': 'api' })
    .setProtectedHeader({ alg: 'ES256' })
    .setSubject(sub)
    .setIssuer(ISSUER)
    .setAudience('eurus-api')
    .setIssuedAt()
    .setExpirationTime(ttl)
    .sign(key);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const args = Object.fromEntries(
    process.argv.slice(2).reduce((acc, a, i, all) => (a.startsWith('--') ? [...acc, [a.slice(2), all[i + 1]?.startsWith('--') || all[i + 1] === undefined ? 'true' : all[i + 1]]] : acc), []),
  );
  const token = args.platform
    ? await mintToken({ tid: '_platform', roles: ['PlatformAdmin'], sub: args.sub })
    : await mintToken({ tid: args.tid, oid: args.oid, roles: (args.roles ?? 'User').split(','), sub: args.sub });
  console.log(token);
}
