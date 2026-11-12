import type { ModuleInfo } from '../../chassis/module-info';

export const governanceInfo: ModuleInfo = {
  name: 'governance',
  mbdService: 'eurus-governance-service',
  prefixes: ["/api/v1/governance"],
  spec: 'MBD §6.9, §15',
  status: 'skeleton',
};
