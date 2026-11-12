import type { ModuleInfo } from '../../chassis/module-info';

export const analyticsInfo: ModuleInfo = {
  name: 'analytics',
  mbdService: 'eurus-analytics-service',
  prefixes: ["/api/v1/analytics", "/api/v1/reports"],
  spec: 'MBD §6.7',
  status: 'skeleton',
};
