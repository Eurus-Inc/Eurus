import { Body, Controller, Get, HttpCode, Inject, Param, Post, Query } from '@nestjs/common';
import { CONFIG, Config } from '../../chassis/config';
import { Tenant } from '../../chassis/auth';
import { invalid } from '../../chassis/problem';
import { parsePage } from '../../chassis/pagination';
import { TenantContext } from '../../chassis/tenant-context';
import { parseObject, requireUuid } from '../../chassis/validate';
import { ConversationService, MessagesAppend } from './conversation.service';

@Controller('api/v1/conversations')
export class ConversationController {
  constructor(
    @Inject(ConversationService) private readonly service: ConversationService,
    @Inject(CONFIG) private readonly config: Config,
  ) {}

  @Post()
  create(@Tenant() ctx: TenantContext, @Body() body: unknown) {
    const input = parseObject<{ datasetIds: string[]; title?: string }>(body, {
      datasetIds: { type: 'uuidArray', required: true, min: 1, max: 20 },
      title: { type: 'string', max: 200 },
    });
    return this.service.create(ctx, input);
  }

  @Get()
  list(@Tenant() ctx: TenantContext, @Query('limit') limit?: string, @Query('cursor') cursor?: string) {
    return this.service.list(ctx, parsePage(this.config.cursorSecret, 'conversations', limit, cursor));
  }

  @Get(':id')
  get(@Tenant() ctx: TenantContext, @Param('id') id: string) {
    return this.service.get(ctx, requireUuid(id, 'conversationId'));
  }

  @Get(':id/messages')
  messages(@Tenant() ctx: TenantContext, @Param('id') id: string, @Query('limit') limit?: string, @Query('cursor') cursor?: string) {
    return this.service.messages(ctx, requireUuid(id, 'conversationId'), parsePage(this.config.cursorSecret, 'messages', limit, cursor));
  }
}

/** Internal API, never routed by the edge. It still validates the caller's own token. */
@Controller('internal/v1/conversations')
export class ConversationInternalController {
  constructor(@Inject(ConversationService) private readonly service: ConversationService) {}

  @Post(':id/messages')
  @HttpCode(201)
  append(@Tenant() ctx: TenantContext, @Param('id') id: string, @Body() body: unknown) {
    const input = parseObject<{ user: unknown; assistant: unknown }>(body, {
      user: { type: 'object', required: true },
      assistant: { type: 'object', required: true },
    });
    const user = input.user as { content?: unknown };
    const assistant = input.assistant as MessagesAppend['assistant'];
    if (typeof user?.content !== 'string' || !user.content) throw invalid('user.content is required');
    if (typeof assistant?.content !== 'string') throw invalid('assistant.content is required');
    if (assistant.citations !== undefined && !Array.isArray(assistant.citations)) throw invalid('assistant.citations must be an array');
    return this.service.append(ctx, requireUuid(id, 'conversationId'), { user: { content: user.content }, assistant });
  }
}
