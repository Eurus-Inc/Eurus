// Checks on an uploaded file before it is stored (review item A5, decision D-3c).
//
// The Content-Type header is only what the client CLAIMS. A file that says "application/pdf" but is really something
// else would reach the parsers in step 7, which are the most exposed code we will run. So the first bytes are checked
// against the claimed type, and the file name (which we show in the UI and log) is cleaned.
// Ideas from RAGFlow (`utility/upload.go`, checks the PDF signature) and DocsGPT (`safe_filename`); our own code.

/** The extensions a name may carry for each supported type. A name without an extension is allowed. */
export const EXTENSIONS: Readonly<Record<string, readonly string[]>> = {
  'application/pdf': ['.pdf'],
  'text/plain': ['.txt', '.text', '.log', '.csv'],
  'text/markdown': ['.md', '.markdown'],
};

/** Longest file name kept, in bytes (UTF-8). Longer names are cut, keeping the extension. */
export const MAX_NAME_BYTES = 200;

/** True if the bytes look like the claimed type. */
export function contentMatches(mediaType: string, body: Buffer): boolean {
  if (mediaType === 'application/pdf') return body.subarray(0, 5).toString('latin1') === '%PDF-';
  // Text must be valid UTF-8 and contain no NUL byte (a NUL almost always means a binary file).
  if (body.includes(0)) return false;
  try {
    new TextDecoder('utf-8', { fatal: true }).decode(body);
    return true;
  } catch {
    return false;
  }
}

/**
 * Cleans a file name for storage and display: removes control characters and path separators (so a name can never
 * act as a path), collapses spaces, and cuts it to MAX_NAME_BYTES while keeping the extension.
 * Returns null if nothing usable is left.
 */
export function cleanFileName(raw: string): string | null {
  // eslint-disable-next-line no-control-regex
  let name = raw.replace(/[\u0000-\u001f\u007f/\\]/g, ' ').replace(/\s+/g, ' ').trim();
  // A name made only of dots ("." or "..") means "this folder" or "the parent folder" to most tools.
  if (!name || /^\.+$/.test(name)) return null;
  if (Buffer.byteLength(name) > MAX_NAME_BYTES) {
    const dot = name.lastIndexOf('.');
    const ext = dot > 0 && name.length - dot <= 10 ? name.slice(dot) : '';
    let stem = name.slice(0, name.length - ext.length);
    while (Buffer.byteLength(stem + ext) > MAX_NAME_BYTES) stem = stem.slice(0, -1);
    name = stem.trimEnd() + ext;
  }
  return name;
}

/** The extension of a name, lower case, with its dot; '' if it has none. */
export function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot > 0 ? name.slice(dot).toLowerCase() : '';
}
