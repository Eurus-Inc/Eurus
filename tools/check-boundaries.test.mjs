import assert from 'node:assert/strict';
import { test } from 'node:test';
import { PY_SUBMODULES, applyBaseline, checkPy, checkTs } from './check-boundaries.mjs';

const TS = 'apps/control/src/modules/tenant/tenant.service.ts';
const PY = 'apps/ai/eurus_ai/modules/retrieval/service.py';
PY_SUBMODULES.add('gateway.service').add('gateway.api').add('retrieval.service');

test('ts: importing another module through its index is allowed', () => {
  assert.deepEqual(checkTs(TS, `import { DatasetService } from '../dataset';`), []);
  assert.deepEqual(checkTs(TS, `import { DatasetService } from '../dataset/index';`), []);
});

test('ts: own files and chassis are allowed', () => {
  assert.deepEqual(checkTs(TS, `import { x } from './tenant.info';\nimport { y } from '../../chassis/tenant-context';`), []);
});

test('ts: deep import into another module is rejected', () => {
  assert.equal(checkTs(TS, `import { DatasetService } from '../dataset/dataset.service';`).length, 1);
  assert.equal(checkTs('apps/control/src/app.module.ts', `import { X } from './modules/tenant/tenant.service';`).length, 1);
});

test('ts: provider SDKs are rejected everywhere', () => {
  assert.equal(checkTs(TS, `import Anthropic from '@anthropic-ai/sdk';`).length, 1);
  assert.equal(checkTs('apps/web/src/App.tsx', `import OpenAI from 'openai';`).length, 1);
});

test('py: importing another module through its package is allowed', () => {
  assert.deepEqual(checkPy(PY, 'from eurus_ai.modules import gateway\nfrom eurus_ai.modules.gateway import complete\n'), []);
  assert.deepEqual(checkPy(PY, 'from .api import router\nfrom eurus_ai.modules.retrieval.service import x\n'), []);
});

test('py: deep import into another module is rejected', () => {
  assert.equal(checkPy(PY, 'from eurus_ai.modules.gateway.service import complete\n').length, 1);
  assert.equal(checkPy(PY, 'from eurus_ai.modules.gateway import service\n').length, 1);
  assert.equal(checkPy(PY, 'import eurus_ai.modules.gateway.service\n').length, 1);
  assert.equal(checkPy(PY, 'from ..gateway.service import complete\n').length, 1);
});

test('py: provider SDKs are allowed only in the gateway module', () => {
  assert.equal(checkPy(PY, 'import anthropic\n').length, 1);
  assert.equal(checkPy(PY, 'from openai import AsyncOpenAI\n').length, 1);
  assert.equal(checkPy(PY, 'from google import genai\n').length, 1);
  assert.deepEqual(checkPy('apps/ai/eurus_ai/modules/gateway/adapters.py', 'import anthropic\nfrom openai import AsyncOpenAI\n'), []);
});

test('control: only chassis/db.ts may import pg or touch the pool', () => {
  const svc = 'apps/control/src/modules/dataset/dataset.service.ts';
  assert.equal(checkTs(svc, `import { Pool } from 'pg';`).length, 1);
  assert.equal(checkTs(svc, `await this.db.pool.query('SELECT 1');`).length, 1);
  assert.deepEqual(checkTs('apps/control/src/chassis/db.ts', `import { Pool } from 'pg';\nthis.pool.query('x');`), []);
  assert.deepEqual(checkTs('apps/control/src/chassis/db.test.ts', `import { Pool } from 'pg';\ndb.pool;`), [], 'tests are exempt');
  assert.deepEqual(checkTs('apps/control/src/testkit.ts', `import { Pool } from 'pg';`), [], 'the testkit is exempt');
  assert.deepEqual(checkTs(svc, `await this.db.platformQuery('SELECT 1');`), []);
});

test('ratchet: a baseline hides only the listed violations, and a fixed one must be removed from it', () => {
  assert.deepEqual(applyBaseline(['a', 'b'], ['a']), ['b']);
  assert.deepEqual(applyBaseline([], []), []);
  assert.deepEqual(applyBaseline(['a'], ['a', 'gone']), ['fixed, remove it from tools/boundaries-baseline.json: gone']);
});
