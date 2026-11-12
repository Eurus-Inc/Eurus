import 'reflect-metadata';
import { NestFactory } from '@nestjs/core';
import { FastifyAdapter, NestFastifyApplication } from '@nestjs/platform-fastify';
import { AppModule } from './app.module';
import { ProblemFilter } from './chassis/problem.filter';

async function bootstrap(): Promise<void> {
  const app = await NestFactory.create<NestFastifyApplication>(AppModule, new FastifyAdapter());
  app.useGlobalFilters(new ProblemFilter());
  app.enableShutdownHooks();
  const port = Number(process.env.EURUS_CONTROL_PORT ?? 8080);
  await app.listen(port, '0.0.0.0');
  console.log(`eurus-control listening on :${port}`);
}

void bootstrap();
