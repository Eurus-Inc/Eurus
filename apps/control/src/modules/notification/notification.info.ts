import type { ModuleInfo } from '../../chassis/module-info';

export const notificationInfo: ModuleInfo = {
  name: 'notification',
  mbdService: 'eurus-notification-service',
  prefixes: ["/api/v1/notifications"],
  spec: 'MBD §6.8',
  status: 'skeleton',
};
