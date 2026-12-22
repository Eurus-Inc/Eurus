// A lint for migration scripts (review item S8).
//
// Our migrations run at start-up, inside one transaction per tenant, while the previous release may still be serving.
// A script that rewrites rows, rewrites a whole table or takes a long write lock therefore becomes DOWNTIME for every
// tenant, and a destructive one breaks the release that is still running. LiteLLM fails CI on row-rewriting
// migrations for exactly this reason. The rules:
//   - no UPDATE or DELETE (backfill data in a separate, resumable job instead);
//   - no ALTER COLUMN ... TYPE (rewrites the whole table under a lock);
//   - no DROP TABLE or DROP COLUMN (destructive; the old release may still use it);
//   - no CREATE INDEX on a table the same script did not create (blocks writes while the index builds).
// A script may opt out of one rule with a comment that says why:  -- migration-lint: allow <rule> because <reason>
// Rule names: data-rewrite, column-type, destructive, index-existing-table.

export type LintRule = 'data-rewrite' | 'column-type' | 'destructive' | 'index-existing-table';

/** Removes `--` comments and string literals, so a word inside them is not mistaken for SQL. */
function code(sql: string): string {
  return sql.replace(/--[^\n]*/g, ' ').replace(/'(?:[^']|'')*'/g, "''");
}

/** Rules this script explicitly allows, each with a reason. A bare "allow" without "because" does not count. */
function allowed(sql: string): Set<string> {
  return new Set([...sql.matchAll(/--\s*migration-lint:\s*allow\s+([a-z-]+)\s+because\s+\S/gi)].map((m) => m[1].toLowerCase()));
}

/** Returns one message per rule the script breaks. Empty means it is safe to run at start-up. */
export function lintMigration(sql: string): string[] {
  const body = code(sql);
  const ok = allowed(sql);
  const problems: string[] = [];
  const flag = (rule: LintRule, message: string) => {
    if (!ok.has(rule)) problems.push(`${rule}: ${message}`);
  };

  // Only at the start of a statement, so "ON UPDATE CASCADE" in a foreign key is not mistaken for a data rewrite.
  if (/(^|;)\s*(UPDATE|DELETE\s+FROM)\b/i.test(body)) flag('data-rewrite', 'UPDATE/DELETE rewrites rows at start-up; use a separate backfill job');
  if (/\bALTER\s+COLUMN\s+\S+\s+(SET\s+DATA\s+)?TYPE\b/i.test(body)) flag('column-type', 'changing a column type rewrites the whole table');
  if (/\bDROP\s+(TABLE|COLUMN)\b/i.test(body) || /\bALTER\s+TABLE\s+\S+\s+DROP\s+(?!CONSTRAINT|DEFAULT|NOT)/i.test(body)) {
    flag('destructive', 'dropping a table or column breaks the release that is still running');
  }

  const created = new Set(
    [...body.matchAll(/\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?("?[\w.]+"?)/gi)].map((m) => m[1].replace(/"/g, '').toLowerCase()),
  );
  for (const m of body.matchAll(/\bCREATE\s+(?:UNIQUE\s+)?INDEX\b[^;]*?\bON\s+(?:ONLY\s+)?("?[\w.]+"?)/gi)) {
    const table = m[1].replace(/"/g, '').toLowerCase();
    if (!created.has(table)) flag('index-existing-table', `index on "${table}", which already holds data, blocks writes while it builds`);
  }
  return problems;
}
