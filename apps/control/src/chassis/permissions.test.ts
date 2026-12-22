// Tests for permissions.ts: the central permission table, and the rule that every protected route names an action.
import 'reflect-metadata';
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { can, PERMISSION_KEY, PERMISSIONS, ROLE_GROUPS } from './permissions';
import { ChassisModule } from './chassis.module';
import { MODULES } from '../modules';

test('platform actions need a platform token; a tenant token never gets them, whatever its roles', () => {
  assert.equal(can({ roles: ['PlatformAdmin'], platform: true }, 'org.create'), true);
  assert.equal(can({ roles: ['PlatformAdmin'], platform: false }, 'org.create'), false);
  assert.equal(can({ roles: ['OrgAdmin'], platform: true }, 'org.create'), false);
});

test('tenant actions need a tenant token and one of the listed roles', () => {
  assert.equal(can({ roles: ['User'], platform: false }, 'dataset.read'), true);
  assert.equal(can({ roles: ['User'], platform: false }, 'dataset.write'), false);
  assert.equal(can({ roles: ['DatasetAdmin'], platform: false }, 'dataset.write'), true);
  assert.equal(can({ roles: ['PlatformAdmin'], platform: true }, 'dataset.read'), false, 'a platform token has no tenant data');
  assert.equal(can({ roles: [], platform: false }, 'dataset.read'), false, 'no role, no access');
});

test('every action names a known scope and at least one role', () => {
  for (const [action, rule] of Object.entries(PERMISSIONS)) {
    assert.ok(rule.scope === 'platform' || rule.scope === 'tenant', action);
    assert.ok(rule.roles.length > 0, action);
  }
  assert.ok(!(ROLE_GROUPS.members as readonly string[]).includes('PlatformAdmin'), 'PlatformAdmin is not a tenant member role');
});

test('every route is either @Public or names a @Permission (nothing protected by accident only)', () => {
  const controllers: Function[] = [ChassisModule, ...MODULES].flatMap((m) => Reflect.getMetadata('controllers', m) ?? []);
  assert.ok(controllers.length >= 3, 'found the controllers');
  const missing: string[] = [];
  for (const ctrl of controllers) {
    for (const name of Object.getOwnPropertyNames(ctrl.prototype)) {
      const handler = ctrl.prototype[name];
      if (name === 'constructor' || typeof handler !== 'function' || Reflect.getMetadata('path', handler) === undefined) continue;
      const open = Reflect.getMetadata('eurus:public', handler) ?? Reflect.getMetadata('eurus:public', ctrl);
      const action = Reflect.getMetadata(PERMISSION_KEY, handler) ?? Reflect.getMetadata(PERMISSION_KEY, ctrl);
      if (!open && !action) missing.push(`${ctrl.name}.${name}`);
      if (action) assert.ok(action in PERMISSIONS, `${ctrl.name}.${name} names unknown action ${action}`);
    }
  }
  assert.deepEqual(missing, []);
});
