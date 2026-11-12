import type { ModuleInfo } from '../../chassis/module-info';

export const liveagentInfo: ModuleInfo = {
  name: 'liveagent',
  mbdService: 'eurus-liveagent-service',
  prefixes: ["/api/v1/handoffs"],
  spec: 'MBD §6.6, §17.11',
  status: 'skeleton',
};
