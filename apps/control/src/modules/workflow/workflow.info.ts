import type { ModuleInfo } from '../../chassis/module-info';

export const workflowInfo: ModuleInfo = {
  name: 'workflow',
  mbdService: 'eurus-workflow-service',
  prefixes: ["/api/v1/workflows", "/api/v1/tools", "/api/v1/taxonomies"],
  spec: 'MBD §6.10, §18.4',
  status: 'skeleton',
};
