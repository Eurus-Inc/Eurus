import type { ModuleInfo } from '../../chassis/module-info';

export const tenantInfo: ModuleInfo = {
  name: 'tenant',
  mbdService: 'eurus-tenant-service',
  prefixes: ["/api/v1/orgs"],
  spec: 'MBD §6.1',
  status: 'in_progress',
};
