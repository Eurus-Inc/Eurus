import { NestFastifyApplication } from '@nestjs/platform-fastify';
import { CONFIG, Config } from './chassis/config';
import { ProblemFilter } from './chassis/problem.filter';

/** Settings shared by the real server and the tests. */
export function configureApp(app: NestFastifyApplication): void {
  const config = app.get<Config>(CONFIG);
  app.useGlobalFilters(new ProblemFilter());
  // Files are uploaded as the raw request body; JSON keeps its own parser. The controller checks the media type.
  const fastify = app.getHttpAdapter().getInstance();
  // Fastify parses text/plain into a string by default; uploads need the raw bytes.
  fastify.removeContentTypeParser('text/plain');
  fastify.addContentTypeParser('*', { parseAs: 'buffer', bodyLimit: config.maxUploadBytes }, (_req, body, done) => done(null, body));
}
