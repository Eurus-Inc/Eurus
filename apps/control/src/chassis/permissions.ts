// Who may do what: one central table instead of role lists repeated on every route (review item S4, D-2k, D-2f).
//
// A route names the ACTION it performs with @Permission('dataset.write'). This file decides which roles may perform
// it and in which SCOPE:
//   - 'platform' actions need a platform token (`eurus.tid` = "_platform"). A tenant token can never perform them,
//     even if it carries the PlatformAdmin role (that was defect M2: a tenant token with PlatformAdmin could create
//     organisations).
//   - 'tenant' actions need a tenant token, for the tenant the token names.
// Every non-public route must name an action. A route with neither @Public nor @Permission is refused for everyone
// (fail closed), and a test checks that no such route exists.
//
// Later, `can()` also receives the resource (for sharing rules or per-record permissions); routes already call it in
// one place, so that can be added without touching them.

import { SetMetadata } from '@nestjs/common';
import { Role } from './tenant-context';

/** Named role groups, so a route never repeats a role list by hand. */
export const ROLE_GROUPS = {
  /** Everyone who belongs to a tenant. */
  members: ['OrgAdmin', 'Admin', 'DatasetAdmin', 'User', 'ExternalUser', 'Builder', 'LiveAgent', 'Auditor'],
  /** People who may change the organisation's knowledge. */
  datasetWriters: ['OrgAdmin', 'Admin', 'DatasetAdmin'],
  /** Operators of the whole platform. */
  platformAdmins: ['PlatformAdmin'],
} as const satisfies Record<string, readonly Role[]>;

interface Rule {
  scope: 'platform' | 'tenant';
  roles: readonly Role[];
}

/** Every action a route can name. Adding a route with a new action means adding one line here. */
export const PERMISSIONS = {
  'org.create': { scope: 'platform', roles: ROLE_GROUPS.platformAdmins },
  'platform.readiness.read': { scope: 'platform', roles: ROLE_GROUPS.platformAdmins },
  'org.read': { scope: 'tenant', roles: ROLE_GROUPS.members },
  'dataset.read': { scope: 'tenant', roles: ROLE_GROUPS.members },
  'dataset.write': { scope: 'tenant', roles: ROLE_GROUPS.datasetWriters },
} as const satisfies Record<string, Rule>;

export type Action = keyof typeof PERMISSIONS;

/** What `can` needs to know about the caller. */
export interface Caller {
  roles: readonly Role[];
  /** true for a `_platform` token, which belongs to no organisation. */
  platform: boolean;
}

/** The one place that answers "may this caller perform this action?". */
export function can(caller: Caller, action: Action): boolean {
  const rule: Rule = PERMISSIONS[action];
  if ((rule.scope === 'platform') !== caller.platform) return false;
  return rule.roles.some((r) => caller.roles.includes(r));
}

export const PERMISSION_KEY = 'eurus:permission';

/** The action this route (or every route of this controller) performs. */
export const Permission = (action: Action) => SetMetadata(PERMISSION_KEY, action);
