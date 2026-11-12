import type { ModuleInfo } from '../../chassis/module-info';

export const assistantInfo: ModuleInfo = {
  name: 'assistant',
  mbdService: 'eurus-assistant-service',
  prefixes: ["/api/v1/assistants", "/api/v1/prompts"],
  spec: 'MBD §6.4, §13, §17.2',
  status: 'skeleton',
};
