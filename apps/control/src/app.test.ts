import 'reflect-metadata';
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { Test } from '@nestjs/testing';
import { FastifyAdapter, NestFastifyApplication } from '@nestjs/platform-fastify';
import { AppModule } from './app.module';
import { ProblemFilter } from './chassis/problem.filter';
import { tenantResourceNames } from './chassis/tenant-context';

let app: NestFastifyApplication;

before(async () => {
  const moduleRef = await Test.createTestingModule({ imports: [AppModule] }).compile();
  app = moduleRef.createNestApplication<NestFastifyApplication>(new FastifyAdapter());
  app.useGlobalFilters(new ProblemFilter());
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

test('readiness lists all ten control-plane modules', async () => {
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
