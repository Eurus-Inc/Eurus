// The generic tenant-isolation test (review item M4, decision D-1b).
//
// Every module that keeps data in tenant schemas must describe, in PROBES below, how to create one of its records
// and how to look it up again through the real API. This file then runs the same checks for every module:
//   - tenant A creates a record;
//   - tenant B cannot read it, cannot see it in a list, and cannot delete it (it gets 404, never the data);
//   - tenant A still can.
// The first test fails if a module registers tenant migrations (it owns tenant tables) but has no probe here, so a
// new module cannot quietly skip the isolation check.
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { registeredTenantMigrations } from './chassis/migrate';
import { startApp } from './testkit';

type Kit = Awaited<ReturnType<typeof startApp>>;
type Tenant = Awaited<ReturnType<Kit['createTenant']>>;

/** How to exercise one module's tenant data through its public API. */
interface Probe {
  /** Creates one record as tenant `t` and returns its id. */
  create(kit: Kit, t: Tenant): Promise<string>;
  /** HTTP status of reading the record as tenant `t` (200 for the owner, 404 for anyone else). */
  read(kit: Kit, t: Tenant, id: string): Promise<number>;
  /** Ids visible in tenant `t`'s list. */
  list(kit: Kit, t: Tenant): Promise<string[]>;
  /** HTTP status of deleting the record as tenant `t`. Must not succeed for another tenant. */
  remove(kit: Kit, t: Tenant, id: string): Promise<number>;
}

/** The user the conversation probe acts as, in both tenants. */
const PROBE_USER = '0193a1c2-0000-7000-8000-00000000babe';

/** One entry per module that owns tenant tables. Adding a module with tenant tables means adding its probe here. */
const PROBES: Record<string, Probe> = {
  dataset: {
    async create(kit, t) {
      const res = await kit.call('POST', '/api/v1/datasets', { token: await t.token(['DatasetAdmin']), body: { name: 'Isolation probe' } });
      assert.equal(res.status, 201);
      return res.json.datasetId;
    },
    async read(kit, t, id) {
      return (await kit.call('GET', `/api/v1/datasets/${id}`, { token: await t.token(['User']) })).status;
    },
    async list(kit, t) {
      const res = await kit.call('GET', '/api/v1/datasets?limit=100', { token: await t.token(['User']) });
      return res.json.items.map((d: { datasetId: string }) => d.datasetId);
    },
    async remove(kit, t, id) {
      return (await kit.call('DELETE', `/api/v1/datasets/${id}`, { token: await t.token(['DatasetAdmin']) })).status;
    },
  },
  // Conversations belong to one user. The probe uses the SAME user id in both tenants, so it also proves that a
  // matching subject in another organisation is no key to this one.
  conversation: {
    async create(kit, t) {
      const res = await kit.call('POST', '/api/v1/conversations', { token: await t.token(['User'], PROBE_USER), body: { title: 'Isolation probe' } });
      assert.equal(res.status, 201);
      return res.json.id;
    },
    async read(kit, t, id) {
      return (await kit.call('GET', `/api/v1/conversations/${id}`, { token: await t.token(['User'], PROBE_USER) })).status;
    },
    async list(kit, t) {
      const res = await kit.call('GET', '/api/v1/conversations?limit=100', { token: await t.token(['User'], PROBE_USER) });
      return res.json.items.map((c: { id: string }) => c.id);
    },
    async remove(kit, t, id) {
      return (await kit.call('DELETE', `/api/v1/conversations/${id}`, { token: await t.token(['User'], PROBE_USER) })).status;
    },
  },
};

let kit: Kit;
let a: Tenant;
let b: Tenant;

before(async () => {
  kit = await startApp(); // importing the app registers every module's tenant migrations
  a = await kit.createTenant();
  b = await kit.createTenant();
});
after(() => kit.close());

test('every module that owns tenant tables has an isolation probe', () => {
  const owners = [...registeredTenantMigrations().keys()].filter((m) => !m.startsWith('test-'));
  assert.ok(owners.length > 0);
  for (const m of owners) assert.ok(PROBES[m], `module "${m}" owns tenant tables but has no isolation probe in isolation.test.ts`);
});

for (const [module, probe] of Object.entries(PROBES)) {
  test(`${module}: another tenant cannot read, list or delete a record; the owner still can`, async () => {
    const id = await probe.create(kit, a);
    assert.equal(await probe.read(kit, a, id), 200, 'the owner reads it');
    assert.equal(await probe.read(kit, b, id), 404, 'another tenant gets 404 (not 403, which would confirm it exists)');
    assert.ok(!(await probe.list(kit, b)).includes(id), 'it is not in the other tenant list');
    assert.equal(await probe.remove(kit, b, id), 404, 'another tenant cannot delete it');
    assert.equal(await probe.read(kit, a, id), 200, 'it survived the attempt');
    assert.ok((await probe.list(kit, a)).includes(id));
  });
}
