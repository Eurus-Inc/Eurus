// The one way this app reports an error.
//
// Throw a Problem anywhere in a request and ProblemFilter turns it into the standard error response
// (RFC 9457 "problem+json"), so clients always see the same shape.

import { HttpException } from '@nestjs/common';

/**
 * An error with an Eurus code of the form EUR-<AREA>-nnnn, for example EUR-DATA-1004.
 * Codes below 1000 are the generic ones for each HTTP status; module-specific codes start at 1000.
 */
export class Problem extends HttpException {
  constructor(
    status: number,
    readonly code: string,
    /** Short human-readable explanation. Shown to the client, so never put secrets or internals in it. */
    detail: string,
    /** For validation failures: one entry per bad field. */
    readonly errors?: { pointer?: string; code: string; message: string }[],
    /** For "try later" answers (503, 429): sent as the Retry-After header and the `retryAfterSeconds` field. */
    readonly retryAfterSeconds?: number,
    /**
     * Extra machine-readable members for this kind of problem (RFC 9457 calls them "extension members"), for example
     * the id of the turn that is blocking a request. Never put secrets or content in them; they go to the client.
     */
    readonly extensions?: Record<string, string | number | boolean>,
  ) {
    super(detail, status);
  }
}

/** 503 for a temporary problem on our side (a dependency is down). The client should retry, not sign in again. */
export const unavailable = (detail: string, retryAfterSeconds = 5) => new Problem(503, 'EUR-API-0503', detail, undefined, retryAfterSeconds);

/** 401: no token, or a token that cannot be trusted. The detail never says which check failed. */
export const unauthenticated = (detail = 'Authentication required') => new Problem(401, 'EUR-API-0401', detail);

/** 403: the caller is who they say they are, but their role does not allow this. */
export const forbidden = (detail = 'Not allowed') => new Problem(403, 'EUR-API-0403', detail);

/**
 * 403 for a valid token whose organisation is disabled (MBD §5.9.1, decision 0015, D-5p). Not 401: signing in again
 * cannot help, and a client that treats 401 as "refresh the session" would loop.
 */
export const orgDisabled = () => new Problem(403, 'EUR-ORG-0403', 'This organization is disabled');

/** 404 for something that does not exist, or that the caller is not allowed to know exists. */
export const notFound = (code: string, what: string) => new Problem(404, code, `${what} not found`);

/** 400 for a request that is malformed or fails validation. */
export const invalid = (detail: string, errors?: Problem['errors']) => new Problem(400, 'EUR-API-0400', detail, errors);

/**
 * The problem `type` for a code (decision D-1c). RFC 9457 says `type` should identify the kind of problem. A URN
 * such as "urn:eurus:error:EUR-API-0404" does that without promising a documentation web page at a URL, and gives
 * clients one stable value to switch on.
 */
export const problemType = (code: string) => `urn:eurus:error:${code}`;

/** Member names of the standard problem body. An extension can never use one of these. */
const RESERVED_MEMBERS = new Set(['type', 'title', 'status', 'detail', 'instance', 'code', 'requestId', 'errors', 'retryable', 'retryAfterSeconds']);

/** Builds the JSON body of an error response. Used by ProblemFilter and by the few hooks that answer before Nest runs. */
export function problemBody(p: {
  status: number;
  title: string;
  code: string;
  detail: string;
  instance: string;
  requestId?: string;
  errors?: Problem['errors'];
  retryAfterSeconds?: number;
  extensions?: Problem['extensions'];
}): Record<string, unknown> {
  // Extension members may not reuse a standard member's name (a `status` extension would silently replace the HTTP
  // status). Such keys are dropped here, and the extensions are spread first so the standard members always win.
  const extensions = Object.fromEntries(Object.entries(p.extensions ?? {}).filter(([k]) => !RESERVED_MEMBERS.has(k)));
  return {
    ...extensions,
    type: problemType(p.code),
    title: p.title,
    status: p.status,
    detail: p.detail,
    instance: p.instance,
    code: p.code,
    // Lets a support engineer find this request in the logs; the same id is in the X-Request-Id response header.
    requestId: p.requestId,
    ...(p.errors ? { errors: p.errors } : {}),
    ...(p.retryAfterSeconds !== undefined ? { retryable: true, retryAfterSeconds: p.retryAfterSeconds } : {}),
  };
}
