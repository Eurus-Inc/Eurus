// Unknown query parameters are refused (review item S4).
//
// A mistyped filter such as ?statsu=failed would otherwise be silently ignored, and the caller would get EVERY row
// while believing they got a filtered list (LiteLLM's comment on the same rule: "a silently ignored filter
// over-returns data"). Request bodies already reject unknown fields (validate.ts); this does the same for the URL.
//
// A route lists the parameters it accepts with @QueryParams('limit', 'cursor'). A route without the decorator
// accepts NONE. The check runs for every route, so a new endpoint cannot forget it.

import { CallHandler, ExecutionContext, Inject, Injectable, NestInterceptor, SetMetadata } from '@nestjs/common';
import { Reflector } from '@nestjs/core';
import { Observable } from 'rxjs';
import { invalid } from './problem';

const QUERY_PARAMS = 'eurus:query-params';

/** The query parameters this route (or every route of this controller) accepts. */
export const QueryParams = (...names: string[]) => SetMetadata(QUERY_PARAMS, names);

@Injectable()
export class QueryParamsInterceptor implements NestInterceptor {
  constructor(@Inject(Reflector) private readonly reflector: Reflector) {}

  intercept(context: ExecutionContext, next: CallHandler): Observable<unknown> {
    const allowed = this.reflector.getAllAndOverride<string[]>(QUERY_PARAMS, [context.getHandler(), context.getClass()]) ?? [];
    const query = (context.switchToHttp().getRequest().query ?? {}) as Record<string, unknown>;
    const unknown = Object.keys(query).filter((k) => !allowed.includes(k));
    if (unknown.length) {
      throw invalid(
        'Request validation failed',
        unknown.map((name) => ({ code: 'unknown_parameter', message: `Unknown query parameter "${name}"` })),
      );
    }
    return next.handle();
  }
}
