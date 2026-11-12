// Registry of the control-plane modules (the MBD's control-plane services).
import { TenantModule, tenantInfo } from './modules/tenant';
import { IdentityModule, identityInfo } from './modules/identity';
import { DatasetModule, datasetInfo } from './modules/dataset';
import { AssistantModule, assistantInfo } from './modules/assistant';
import { ConversationModule, conversationInfo } from './modules/conversation';
import { GovernanceModule, governanceInfo } from './modules/governance';
import { NotificationModule, notificationInfo } from './modules/notification';
import { AnalyticsModule, analyticsInfo } from './modules/analytics';
import { LiveagentModule, liveagentInfo } from './modules/liveagent';
import { WorkflowModule, workflowInfo } from './modules/workflow';
import type { ModuleInfo } from './chassis/module-info';

export const MODULES = [
  TenantModule,
  IdentityModule,
  DatasetModule,
  AssistantModule,
  ConversationModule,
  GovernanceModule,
  NotificationModule,
  AnalyticsModule,
  LiveagentModule,
  WorkflowModule,
];

export const MODULE_INFO: ModuleInfo[] = [
  tenantInfo,
  identityInfo,
  datasetInfo,
  assistantInfo,
  conversationInfo,
  governanceInfo,
  notificationInfo,
  analyticsInfo,
  liveagentInfo,
  workflowInfo,
];
