import type { ModuleInfo } from '../../chassis/module-info';

export const datasetInfo: ModuleInfo = {
  name: 'dataset',
  mbdService: 'eurus-dataset-service',
  prefixes: ["/api/v1/datasets"],
  spec: 'MBD §6.3',
  status: 'in_progress',
};
