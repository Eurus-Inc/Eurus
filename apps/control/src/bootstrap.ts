import { NestFastifyApplication } from '@nestjs/platform-fastify';
import { CONFIG, Config } from './chassis/config';
import { ProblemFilter } from './chassis/problem.filter';

const PROBLEM = 'application/problem+json';

/** Settings shared by the real server and the tests. */
export function configureApp(app: NestFastifyApplication): void {
  const config = app.get<Config>(CONFIG);
  app.useGlobalFilters(new ProblemFilter());
  const fastify = app.getHttpAdapter().getInstance();

  // Refuse requests with no credentials before any body is read, so an anonymous caller cannot make the server
  // buffer a large upload. The guard still validates the token itself.
  fastify.addHook('onRequest', (req, reply, done) => {
    if (!req.url.startsWith('/healthz') && !req.headers.authorization) {
      reply.code(401).header('content-type', PROBLEM).send({
        type: 'about:blank', title: 'Unauthorized', status: 401, code: 'EUR-API-0401', detail: 'Authentication required', instance: req.url,
      });
      return;
    }
    done();
  });

  // Files are uploaded as the raw request body; JSON keeps its own parser. The controller checks the media type.
  // Fastify parses text/plain into a string by default; uploads need the raw bytes.
  fastify.removeContentTypeParser('text/plain');
  fastify.addContentTypeParser('*', { parseAs: 'buffer', bodyLimit: config.maxUploadBytes }, (_req, body, done) => done(null, body));
}
