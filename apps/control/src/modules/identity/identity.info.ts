import type { ModuleInfo } from '../../chassis/module-info';

export const identityInfo: ModuleInfo = {
  name: 'identity',
  mbdService: 'eurus-identity-service',
  prefixes: ["/api/v1/users", "/api/v1/groups", "/api/v1/auth"],
  spec: 'MBD §6.2, §16',
  status: 'skeleton',
};
