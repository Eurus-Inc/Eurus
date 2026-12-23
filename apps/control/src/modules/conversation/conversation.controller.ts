// The user-facing routes of the conversation module. Thin on purpose: check the input, call the service, set the
// status code. Every route acts on the CALLER's own conversations only; the services put the caller in every query.

import { Body, Controller, Delete, Get, HttpCode, Inject, Param, Patch, Post, Put, Query, Res } from '@nestjs/common';
import { FastifyReply } from 'fastify';
import { Tenant } from '../../chassis/auth';
import { CONFIG, Config } from '../../chassis/config';
import { parsePage } from '../../chassis/pagination';
import { Permission } from '../../chassis/permissions';
import { invalid } from '../../chassis/problem';
import { QueryParams } from '../../chassis/query-params';
import { TenantContext } from '../../chassis/tenant-context';
import { requireUuid } from '../../chassis/validate';
import { ConversationService } from './conversation.service';
import { parseCreate, parseFeedback, parseRename, parseSelect, parseSettings } from './conversation.validate';

/** Reads an optional true/false query parameter. Anything else is refused rather than guessed. */
function flag(value: string | undefined, name: string): boolean {
  if (value === undefined || value === 'false') return false;
  if (value === 'true') return true;
  throw invalid(`${name} must be true or false`);
}

@Controller('api/v1/conversations')
@Permission('conversation.use')
export class ConversationController {
  constructor(
    @Inject(ConversationService) private readonly service: ConversationService,
    @Inject(CONFIG) private readonly config: Config,
  ) {}

  /** 201 when created; 200 when the same id was already created by this user (a retried create). */
  @Post()
  async create(@Tenant() ctx: TenantContext, @Body() body: unknown, @Res({ passthrough: true }) reply: FastifyReply) {
    const result = await this.service.create(ctx, parseCreate(body));
    reply.code(result.created ? 201 : 200);
    return result.conversation;
  }

  @Get()
  @QueryParams('limit', 'cursor')
  list(@Tenant() ctx: TenantContext, @Query('limit') limit?: string, @Query('cursor') cursor?: string) {
    return this.service.list(ctx, parsePage(this.config.cursorSecret, 'conversations', limit, cursor));
  }

  @Get(':conversationId')
  get(@Tenant() ctx: TenantContext, @Param('conversationId') id: string) {
    return this.service.get(ctx, requireUuid(id, 'conversationId'));
  }

  @Patch(':conversationId')
  rename(@Tenant() ctx: TenantContext, @Param('conversationId') id: string, @Body() body: unknown) {
    return this.service.rename(ctx, requireUuid(id, 'conversationId'), parseRename(body));
  }

  /** Answers 200 with `purgeAt`, so the UI can say when the conversation will be removed for good. */
  @Delete(':conversationId')
  @HttpCode(200)
  remove(@Tenant() ctx: TenantContext, @Param('conversationId') id: string) {
    return this.service.remove(ctx, requireUuid(id, 'conversationId'));
  }

  @Get(':conversationId/messages')
  @QueryParams('limit', 'cursor', 'order', 'includeVariants')
  history(
    @Tenant() ctx: TenantContext,
    @Param('conversationId') id: string,
    @Query('limit') limit?: string,
    @Query('cursor') cursor?: string,
    @Query('order') order?: string,
    @Query('includeVariants') includeVariants?: string,
  ) {
    if (order !== undefined && order !== 'asc' && order !== 'desc') throw invalid('order must be asc or desc');
    const desc = order === 'desc';
    const allVariants = flag(includeVariants, 'includeVariants');
    // The cursor is bound to the order and variant choice it was made for, so it cannot be replayed with others.
    const kind = `messages:${desc ? 'desc' : 'asc'}:${allVariants ? 'all' : 'selected'}`;
    return this.service.history(ctx, requireUuid(id, 'conversationId'), parsePage(this.config.cursorSecret, kind, limit, cursor), { desc, allVariants });
  }

  @Get(':conversationId/messages/:messageId')
  getMessage(@Tenant() ctx: TenantContext, @Param('conversationId') id: string, @Param('messageId') messageId: string) {
    return this.service.getMessage(ctx, requireUuid(id, 'conversationId'), requireUuid(messageId, 'messageId'));
  }

  /** `{selected: true}`: show this earlier completed answer instead of the current one. */
  @Patch(':conversationId/messages/:messageId')
  select(@Tenant() ctx: TenantContext, @Param('conversationId') id: string, @Param('messageId') messageId: string, @Body() body: unknown) {
    parseSelect(body);
    return this.service.selectVariant(ctx, requireUuid(id, 'conversationId'), requireUuid(messageId, 'messageId'));
  }

  /** Every version of an edited question, oldest first (the "‹ 1 / 2 ›" switcher). */
  @Get(':conversationId/turns/:turnId/versions')
  versions(@Tenant() ctx: TenantContext, @Param('conversationId') id: string, @Param('turnId') turnId: string) {
    return this.service.versions(ctx, requireUuid(id, 'conversationId'), requireUuid(turnId, 'turnId'));
  }
}

@Controller('api/v1/feedback')
@Permission('conversation.use')
export class FeedbackController {
  constructor(@Inject(ConversationService) private readonly service: ConversationService) {}

  @Get('reasons')
  reasons() {
    return this.service.feedbackReasons();
  }

  @Put('messages/:messageId')
  put(@Tenant() ctx: TenantContext, @Param('messageId') messageId: string, @Body() body: unknown) {
    return this.service.putFeedback(ctx, requireUuid(messageId, 'messageId'), parseFeedback(body));
  }

  @Delete('messages/:messageId')
  @HttpCode(204)
  async remove(@Tenant() ctx: TenantContext, @Param('messageId') messageId: string) {
    await this.service.deleteFeedback(ctx, requireUuid(messageId, 'messageId'));
  }
}

/** The tenant's conversation policies: delete window, retention and question limit. Everyone reads; admins change. */
@Controller('api/v1/conversation-settings')
export class ConversationSettingsController {
  constructor(@Inject(ConversationService) private readonly service: ConversationService) {}

  @Get()
  @Permission('conversation.settings.read')
  get(@Tenant() ctx: TenantContext) {
    return this.service.getSettings(ctx);
  }

  @Put()
  @Permission('conversation.settings.write')
  put(@Tenant() ctx: TenantContext, @Body() body: unknown) {
    return this.service.putSettings(ctx, parseSettings(body));
  }
}
