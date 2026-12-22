#!/usr/bin/env node
// Enforces the structural rules that keep modules separable and the database safe:
//   1. A module is imported only through its public entry point
//      (modules/<name>/index.ts or modules/<name>/__init__.py).
//   2. Model-provider SDKs are imported only inside apps/ai/eurus_ai/modules/gateway.
//   3. In apps/control, only chassis/db.ts may use the connection pool (`.pool`) or import the `pg` driver
//      (decision D-1e). Everything else goes through Db.withTenant / transaction / platformQuery, so tenant data is
//      reached only through a transaction pinned to the tenant's schema. Tests and the testkit are exempt.
//
// It is a RATCHET (decision D-1q, the "shrink-only baseline" idea from Onyx): violations that already existed when a
// rule was introduced may be listed in tools/boundaries-baseline.json. A violation NOT in that list fails the check,
// and so does a listed one that no longer occurs (remove it, so the list can only get shorter). Today the list is empty.
// Usage: node tools/check-boundaries.mjs   (exit code 1 when a rule is broken)
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, posix, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const TS_PROVIDER_SDKS = [/^@anthropic-ai\//, /^openai($|\/)/, /^@google\/(genai|generative-ai)($|\/)/];
const PY_PROVIDER_SDKS = [/^anthropic($|\.)/, /^openai($|\.)/, /^google\.(genai|generativeai)($|\.)/];
const PY_GATEWAY = 'apps/ai/eurus_ai/modules/gateway/';

/** Returns the module name a repo-relative posix path belongs to, with the rest of the path. */
function moduleOf(path, modulesRoot) {
  if (!path.startsWith(modulesRoot)) return null;
  const [name, ...rest] = path.slice(modulesRoot.length).split('/');
  return name ? { name, rest: rest.join('/') } : null;
}

/** Control-plane source that runs in production (not tests, not the test helpers). */
function isControlRuntimeFile(file) {
  return file.startsWith('apps/control/src/') && !/\.test\.ts$/.test(file) && !/testkit\.ts$/.test(file);
}

/**
 * Applies the ratchet: returns the problems to report. New violations are reported as they are; baseline entries that
 * no longer occur are reported too, so the baseline is shrunk as soon as something is fixed.
 */
export function applyBaseline(problems, baseline) {
  const known = new Set(baseline);
  const found = new Set(problems);
  return [
    ...problems.filter((p) => !known.has(p)),
    ...baseline.filter((b) => !found.has(b)).map((b) => `fixed, remove it from tools/boundaries-baseline.json: ${b}`),
  ];
}

export function checkTs(file, source) {
  const problems = [];
  const modulesRoot = 'apps/control/src/modules/';
  const own = moduleOf(file, modulesRoot)?.name;
  const specifiers = [...source.matchAll(/(?:\bfrom|\bimport|\brequire\()\s*['"]([^'"]+)['"]/g)].map((m) => m[1]);
  if (isControlRuntimeFile(file) && file !== 'apps/control/src/chassis/db.ts') {
    if (specifiers.includes('pg')) problems.push(`${file}: imports the "pg" driver; only chassis/db.ts may (use Db instead)`);
    if (/\.pool\b/.test(source)) problems.push(`${file}: uses the database pool directly; use Db.withTenant, Db.transaction or Db.platformQuery`);
  }
  for (const spec of specifiers) {
    if (TS_PROVIDER_SDKS.some((re) => re.test(spec))) {
      problems.push(`${file}: imports provider SDK "${spec}"; model calls go through the gateway module in apps/ai`);
      continue;
    }
    if (!spec.startsWith('.')) continue;
    const target = moduleOf(posix.normalize(posix.join(posix.dirname(file), spec)), modulesRoot);
    if (!target || target.name === own) continue;
    if (target.rest !== '' && target.rest !== 'index') {
      problems.push(`${file}: deep import "${spec}" into module "${target.name}"; import from its index instead`);
    }
  }
  return problems;
}

export function checkPy(file, source) {
  const problems = [];
  const modulesRoot = 'apps/ai/eurus_ai/modules/';
  const own = moduleOf(file, modulesRoot)?.name;
  const pkgParts = file.replace(/^apps\/ai\//, '').replace(/\.py$/, '').split('/');
  // For a module file the package is its directory; for __init__.py it is the directory too.
  const pkg = pkgParts.slice(0, -1);

  const imported = [];
  for (const line of source.split('\n')) {
    let m = line.match(/^\s*from\s+(\.*)([\w.]*)\s+import\s+(.+)$/);
    if (m) {
      const [, dots, rest, names] = m;
      let base = rest;
      if (dots) {
        const up = pkg.slice(0, pkg.length - (dots.length - 1));
        base = [...up, ...(rest ? rest.split('.') : [])].join('.');
      }
      imported.push(base);
      // "from eurus_ai.modules import x" and "from eurus_ai.modules.x import y" name deeper paths.
      for (const n of names.replace(/[()]/g, '').split(',')) {
        const name = n.trim().split(/\s+as\s+/)[0];
        if (name && name !== '*') imported.push(`${base}.${name}`);
      }
      continue;
    }
    m = line.match(/^\s*import\s+(.+)$/);
    if (m) for (const n of m[1].split(',')) imported.push(n.trim().split(/\s+as\s+/)[0]);
  }

  const reported = new Set();
  for (const name of imported) {
    if (PY_PROVIDER_SDKS.some((re) => re.test(name)) && !file.startsWith(PY_GATEWAY)) {
      const sdk = name.split('.').slice(0, name.startsWith('google.') ? 2 : 1).join('.');
      if (!reported.has(sdk)) {
        reported.add(sdk);
        problems.push(`${file}: imports provider SDK "${sdk}"; only the gateway module may do that`);
      }
      continue;
    }
    const parts = name.split('.');
    if (parts[0] !== 'eurus_ai' || parts[1] !== 'modules' || parts.length < 4) continue;
    const target = parts[2];
    if (target === own) continue;
    // parts[3] is either a submodule (forbidden) or a public name re-exported by __init__ (allowed).
    const key = `${target}.${parts[3]}`;
    if (PY_SUBMODULES.has(key) && !reported.has(key)) {
      reported.add(key);
      problems.push(`${file}: deep import of "${parts.slice(0, 4).join('.')}"; import from eurus_ai.modules.${target} instead`);
    }
  }
  return problems;
}

/** "<module>.<submodule>" for every .py file or package inside a module; filled by scan(). */
export const PY_SUBMODULES = new Set();

function walk(dir, out = []) {
  for (const entry of readdirSync(dir)) {
    if (['node_modules', 'dist', '.venv', '__pycache__'].includes(entry)) continue;
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) walk(full, out);
    else out.push(full);
  }
  return out;
}

export function scan(repoRoot) {
  const rel = (p) => relative(repoRoot, p).split(sep).join('/');
  const exists = (p) => {
    try {
      return statSync(p).isDirectory();
    } catch {
      return false;
    }
  };
  const problems = [];

  const pyRoot = join(repoRoot, 'apps/ai/eurus_ai');
  const pyFiles = exists(pyRoot) ? walk(pyRoot).filter((f) => f.endsWith('.py')) : [];
  for (const f of pyFiles) {
    const m = moduleOf(rel(f), 'apps/ai/eurus_ai/modules/');
    if (!m || !m.rest) continue;
    const first = m.rest.split('/')[0].replace(/\.py$/, '');
    if (first !== '__init__') PY_SUBMODULES.add(`${m.name}.${first}`);
  }
  for (const f of pyFiles) problems.push(...checkPy(rel(f), readFileSync(f, 'utf8')));

  for (const root of ['apps/control/src', 'apps/web/src']) {
    const abs = join(repoRoot, root);
    if (!exists(abs)) continue;
    for (const f of walk(abs).filter((p) => /\.(ts|tsx|mts|js|mjs)$/.test(p))) {
      problems.push(...checkTs(rel(f), readFileSync(f, 'utf8')));
    }
  }
  return problems;
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..');
  const baseline = JSON.parse(readFileSync(join(repoRoot, 'tools/boundaries-baseline.json'), 'utf8'));
  const problems = applyBaseline(scan(repoRoot), baseline);
  for (const p of problems) console.error(p);
  if (problems.length) {
    console.error(`\n${problems.length} boundary violation(s)`);
    process.exit(1);
  }
  console.log('boundaries ok');
}
