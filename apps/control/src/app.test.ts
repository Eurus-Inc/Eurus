// Whole-app tests: the real app (all modules and the chassis) starts against the real database,
// and requests are sent to it in memory, without opening a network port.
import 'reflect-metadata';
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { Test } from '@nestjs/testing';
import { FastifyAdapter, NestFastifyApplication } from '@nestjs/platform-fastify';
import { AppModule } from './app.module';
import { configureApp } from './bootstrap';
import { tenantResourceNames } from './chassis/tenant-context';

let app: NestFastifyApplication;

before(async () => {
  const moduleRef = await Test.createTestingModule({ imports: [AppModule] }).compile();
  app = moduleRef.createNestApplication<NestFastifyApplication>(new FastifyAdapter());
  configureApp(app);
  await app.init();
  await app.getHttpAdapter().getInstance().ready();
});

after(async () => {
  await app.close();
});

test('liveness answers', async () => {
  const res = await app.inject({ method: 'GET', url: '/healthz/live' });
  assert.equal(res.statusCode, 200);
  assert.deepEqual(res.json(), { status: 'ok' });
});

test('readiness reaches the real database and lists all ten control-plane modules', async () => {
  const res = await app.inject({ method: 'GET', url: '/healthz/ready' });
  assert.equal(res.statusCode, 200);
  const names = res.json().modules.map((m: { name: string }) => m.name);
  assert.deepEqual(names, [
    'tenant',
    'identity',
    'dataset',
    'assistant',
    'conversation',
    'governance',
    'notification',
    'analytics',
    'liveagent',
    'workflow',
  ]);
});

test('start-up created the platform schema', async () => {
  const { Db } = await import('./chassis/db');
  const rows = await app.get(Db).pool.query(`SELECT 1 FROM information_schema.schemata WHERE schema_name = 'platform'`);
  assert.equal(rows.rowCount, 1);
});

test('unknown routes return problem+json', async () => {
  const res = await app.inject({ method: 'GET', url: '/api/v1/nope' });
  assert.equal(res.statusCode, 404);
  assert.match(String(res.headers['content-type']), /application\/problem\+json/);
  assert.equal(res.json().code, 'EUR-API-0404');
});

test('tenant resource names follow the naming convention', () => {
  assert.deepEqual(tenantResourceNames('acme'), {
    postgresSchema: 't_acme',
    neo4jTenantId: 'acme',
    objectPrefix: 't-acme',
    redisPrefix: 'eurus:acme:',
  });
  assert.throws(() => tenantResourceNames('Bad Key'));
});
