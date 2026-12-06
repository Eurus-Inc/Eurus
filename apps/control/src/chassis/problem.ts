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
  ) {
    super(detail, status);
  }
}

/** 401: no token, or a token that cannot be trusted. The detail never says which check failed. */
export const unauthenticated = (detail = 'Authentication required') => new Problem(401, 'EUR-API-0401', detail);

/** 403: the caller is who they say they are, but their role does not allow this. */
export const forbidden = (detail = 'Not allowed') => new Problem(403, 'EUR-API-0403', detail);

/** 404 for something that does not exist, or that the caller is not allowed to know exists. */
export const notFound = (code: string, what: string) => new Problem(404, code, `${what} not found`);

/** 400 for a request that is malformed or fails validation. */
export const invalid = (detail: string, errors?: Problem['errors']) => new Problem(400, 'EUR-API-0400', detail, errors);
