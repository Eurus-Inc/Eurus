import { FastifyAdapter, NestFastifyApplication } from '@nestjs/platform-fastify';
import { CONFIG, Config } from './chassis/config';
import { problemBody } from './chassis/problem';
import { ProblemFilter } from './chassis/problem.filter';
import { AppLogger, RequestContext, requestIdFrom, runWithRequest } from './chassis/request-context';

/**
 * The web server (Fastify) settings. Used by main.ts and by the tests, so both run the same server.
 *   - Request ids (decision D-1g): an inbound X-Request-Id is kept only if it looks like an id, otherwise we make one.
 *   - Trusted proxies (decision D-1p): only these may tell us the client address through X-Forwarded-For.
 */
export function createAdapter(config: Pick<Config, 'trustedProxies'>): FastifyAdapter {
  return new FastifyAdapter({
    genReqId: (req: { headers: Record<string, string | string[] | undefined> }) => requestIdFrom(req.headers['x-request-id']),
    // Fastify would otherwise copy ANY X-Request-Id value as-is; genReqId above does the checking instead.
    requestIdHeader: false,
    trustProxy: config.trustedProxies.length ? [...config.trustedProxies] : false,
  });
}

/**
 * Settings applied to the app both when it really runs (main.ts) and in tests.
 * Keeping them in one place means tests exercise the same setup as production.
 */
export function configureApp(app: NestFastifyApplication): void {
  const config = app.get<Config>(CONFIG);
  const logger = new AppLogger(config.logLevel, undefined, {
    service: 'eurus-control',
    version: config.version,
    env: config.environment,
    region: config.region,
  });
  app.useLogger(logger);
  app.useGlobalFilters(new ProblemFilter());
  const fastify = app.getHttpAdapter().getInstance();

  // First thing for every request: give it a context (request id now; user and tenant once the token is verified),
  // send the id back to the caller, and run the rest of the request inside that context so every log line carries it.
  fastify.addHook('onRequest', (req, reply, done) => {
    const ctx: RequestContext = { requestId: req.id };
    (req as unknown as { eurusCtx: RequestContext }).eurusCtx = ctx;
    reply.header('x-request-id', req.id);
    runWithRequest(ctx, done);
  });

  // Turn away requests that carry a body but no credentials BEFORE the body is read. Reads (GET) are left alone, so
  // an unknown route still answers 404 as before. Without this, an anonymous caller could
  // make the server buffer a large upload before the auth guard ever runs. The guard still checks the token itself.
  fastify.addHook('onRequest', (req, reply, done) => {
    if (['POST', 'PUT', 'PATCH'].includes(req.method) && !req.headers.authorization) {
      reply
        .code(401)
        .header('content-type', 'application/problem+json')
        .send(problemBody({ status: 401, title: 'Unauthorized', code: 'EUR-API-0401', detail: 'Authentication required', instance: req.url, requestId: req.id }));
      return;
    }
    done();
  });

  // One access-log line per request: what was called, the answer, how long it took and from where. The path is logged
  // without its query string, which can carry search terms. Health checks are skipped: they would flood the log.
  fastify.addHook('onResponse', (req, reply, done) => {
    const path = req.url.split('?')[0];
    if (!path.startsWith('/healthz/')) {
      const ctx = (req as unknown as { eurusCtx?: RequestContext }).eurusCtx ?? { requestId: req.id };
      runWithRequest(ctx, () =>
        logger.emit('info', 'http', 'request finished', {
          method: req.method,
          path,
          status: reply.statusCode,
          duration_ms: Math.round(reply.elapsedTime),
          ip: req.ip,
        }),
      );
    }
    done();
  });

  // Files arrive as the raw request body, so any content type other than JSON is kept as bytes (a Buffer) and the
  // controller decides whether it is an allowed media type. Fastify parses text/plain as a string by default, which
  // would damage binary-safe handling and checksums, so that parser is replaced. Oversized bodies are cut off here.
  fastify.removeContentTypeParser('text/plain');
  fastify.addContentTypeParser('*', { parseAs: 'buffer', bodyLimit: config.maxUploadBytes }, (_req: unknown, body: Buffer, done: (e: Error | null, b?: Buffer) => void) =>
    done(null, body),
  );
}
