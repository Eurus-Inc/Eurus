import { HttpException } from '@nestjs/common';

/** An error with an Eurus code (EUR-<AREA>-nnnn); rendered as problem+json by ProblemFilter. */
export class Problem extends HttpException {
  constructor(
    status: number,
    readonly code: string,
    detail: string,
    readonly errors?: { pointer?: string; code: string; message: string }[],
  ) {
    super(detail, status);
  }
}

export const notFound = (code: string, what: string) => new Problem(404, code, `${what} not found`);
export const forbidden = (detail = 'Not allowed') => new Problem(403, 'EUR-API-0403', detail);
export const unauthenticated = (detail = 'Authentication required') => new Problem(401, 'EUR-API-0401', detail);
export const invalid = (detail: string, errors?: Problem['errors']) => new Problem(400, 'EUR-API-0400', detail, errors);
