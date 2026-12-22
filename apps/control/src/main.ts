// Starts the control-plane app as a real server.

import 'reflect-metadata';
import { Logger } from '@nestjs/common';
import { NestFactory } from '@nestjs/core';
import { NestFastifyApplication } from '@nestjs/platform-fastify';
import { AppModule } from './app.module';
import { createAdapter, configureApp } from './bootstrap';
import { loadConfig } from './chassis/config';
import { armShutdownDeadline } from './chassis/lifecycle';

async function bootstrap(): Promise<void> {
  // Read the settings first: a bad configuration stops the process here, with one message listing every problem.
  const config = loadConfig();
  // bufferLogs keeps Nest's start-up messages until our JSON logger is installed in configureApp.
  const app = await NestFactory.create<NestFastifyApplication>(AppModule, createAdapter(config), { bufferLogs: true });
  configureApp(app);
  // On SIGTERM/SIGINT Nest runs the shutdown hooks (see chassis/lifecycle.ts for the order).
  app.enableShutdownHooks();
  // ...and if they take longer than the grace period, the process exits anyway, before the platform's hard kill.
  armShutdownDeadline(config.shutdownGraceMs);
  const port = Number(process.env.EURUS_CONTROL_PORT ?? 8080);
  await app.listen(port, '0.0.0.0');
  new Logger('Main').log(`eurus-control listening on :${port}`);
}

void bootstrap();
