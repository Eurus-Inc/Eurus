import { NestFastifyApplication } from '@nestjs/platform-fastify';
import { ProblemFilter } from './chassis/problem.filter';

/**
 * Settings applied to the app both when it really runs (main.ts) and in tests.
 * Keeping them in one place means tests exercise the same setup as production.
 */
export function configureApp(app: NestFastifyApplication): void {
  app.useGlobalFilters(new ProblemFilter());
}

