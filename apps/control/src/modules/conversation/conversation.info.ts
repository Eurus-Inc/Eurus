import type { ModuleInfo } from '../../chassis/module-info';

export const conversationInfo: ModuleInfo = {
  name: 'conversation',
  mbdService: 'eurus-conversation-service',
  prefixes: ['/api/v1/conversations', '/api/v1/feedback', '/api/v1/conversation-settings', '/internal/v1'],
  spec: 'MBD §6.5, §17.4-§17.7',
  status: 'in_progress',
};
