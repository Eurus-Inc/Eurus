// Keeps contracts/errors.json (the published list of error codes) and the code in step (review item S2).
// Before this test the registry existed but nothing checked it, so a new code could ship without being documented.
//   - Every code the control plane can return is in the registry.
//   - The filter's table of generic codes matches the registry's EUR-API entries exactly.
//   - Every code has the form EUR-<AREA>-nnnn, and module (domain) codes are 1000 or more.
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { GENERIC_CODES, UNEXPECTED_CODE } from './problem.filter';

// Tests run from apps/control/dist/chassis, so the repository root is four levels up.
const repo = join(__dirname, '../../../..');
const registry: Record<string, string> = JSON.parse(readFileSync(join(repo, 'contracts/errors.json'), 'utf8'));
const codes = Object.keys(registry);

/**
 * Codes the MBD itself defines keep the MBD's numbers, even below 1000 (decision 0016, D-6i; this also settles the old
 * D8). The "1000 or more" rule is for codes we invent. Each entry names where the MBD defines it.
 */
const MBD_DEFINED = (code: string) =>
  code === 'EUR-ORG-0409' || // MBD tenant API: organisation key already in use
  code === 'EUR-ORG-0403' || // MBD §5.9.1: disabled organisation
  code === 'EUR-RET-0503' || // MBD §10.14: no dataset could be searched (retrieval, step 8)
  /^EUR-LLM-00\d\d$/.test(code); // MBD §12.3.12: the model gateway's catalogue

function sourceFiles(dir: string, out: string[] = []): string[] {
  for (const e of readdirSync(dir)) {
    const p = join(dir, e);
    if (statSync(p).isDirectory()) sourceFiles(p, out);
    else if (p.endsWith('.ts') && !p.endsWith('.test.ts') && !p.endsWith('testkit.ts')) out.push(p);
  }
  return out;
}

test('every error code used in the control-plane source is in contracts/errors.json', () => {
  const used = new Set<string>();
  for (const f of sourceFiles(join(repo, 'apps/control/src'))) {
    // Only codes inside string literals: a code mentioned in a comment is an example, not something we return.
    for (const m of readFileSync(f, 'utf8').matchAll(/['"`](EUR-[A-Z]+-\d{4})['"`]/g)) used.add(m[1]);
  }
  assert.ok(used.size > 5, 'the scan found the codes');
  const missing = [...used].filter((c) => !(c in registry));
  assert.deepEqual(missing, [], `codes missing from contracts/errors.json: ${missing.join(', ')}`);
});

test("the filter's generic codes are exactly the registry's EUR-API entries", () => {
  const fromFilter = new Set([...Object.values(GENERIC_CODES), UNEXPECTED_CODE]);
  const fromRegistry = new Set(codes.filter((c) => c.startsWith('EUR-API-')));
  assert.deepEqual([...fromFilter].sort(), [...fromRegistry].sort());
  for (const [status, code] of Object.entries(GENERIC_CODES)) assert.equal(code, `EUR-API-0${status}`, 'generic codes mirror their HTTP status');
});

test('codes have the right shape, and module codes are 1000 or more', () => {
  for (const c of codes) {
    assert.match(c, /^EUR-[A-Z]+-\d{4}$/, c);
    const [, area, num] = c.split('-');
    if (area !== 'API' && !MBD_DEFINED(c)) assert.ok(Number(num) >= 1000, `${c}: module codes start at 1000`);
    assert.ok(registry[c].length > 0, `${c} has a description`);
  }
});
