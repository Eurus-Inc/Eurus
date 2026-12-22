// Tests for file-checks.ts: the first-bytes check and the file-name cleaning (decision D-3c).
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { cleanFileName, contentMatches, extensionOf, MAX_NAME_BYTES } from './file-checks';

test('a PDF must start with %PDF-; text must be UTF-8 without NUL', () => {
  assert.equal(contentMatches('application/pdf', Buffer.from('%PDF-1.4 ...')), true);
  assert.equal(contentMatches('application/pdf', Buffer.from('<html>')), false);
  assert.equal(contentMatches('text/plain', Buffer.from('héllo wörld')), true);
  assert.equal(contentMatches('text/markdown', Buffer.from([0x23, 0x20, 0x00])), false, 'NUL byte');
  assert.equal(contentMatches('text/plain', Buffer.from([0xff, 0xfe, 0x41])), false, 'not valid UTF-8');
});

test('names lose control characters and path separators, and cannot be only dots', () => {
  assert.equal(cleanFileName('a/b\\c\td\u0000e.txt'), 'a b c d e.txt');
  assert.equal(cleanFileName('   spaced    out.md  '), 'spaced out.md');
  assert.equal(cleanFileName('..'), null);
  assert.equal(cleanFileName('\u0001\u0002'), null);
});

test('long names are cut to the byte limit and keep their extension, also with multi-byte characters', () => {
  const long = `${'名'.repeat(150)}.pdf`;
  const cut = cleanFileName(long)!;
  assert.ok(Buffer.byteLength(cut) <= MAX_NAME_BYTES);
  assert.ok(cut.endsWith('.pdf'));
  assert.equal(extensionOf('Report.PDF'), '.pdf');
  assert.equal(extensionOf('noext'), '');
  assert.equal(extensionOf('.hidden'), '');
});
