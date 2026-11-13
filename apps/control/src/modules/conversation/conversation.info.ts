import type { ModuleInfo } from '../../chassis/module-info';

export const conversationInfo: ModuleInfo = {
  name: 'conversation',
  mbdService: 'eurus-conversation-service',
  prefixes: ["/api/v1/conversations", "/api/v1/feedback"],
  spec: 'MBD §6.5, §17.4',
  status: 'in_progress',
};
