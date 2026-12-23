// The orchestrator-facing routes (see turn.service.ts for what each one does).
//
// PILOT RISK (decision D-4x): these accept the user's own token, so a user could write a made-up "answer" into their
// OWN conversation. It affects only that user and the analytics. The /internal/ prefix must be blocked at the edge
// (load balancer or reverse proxy), and step 9 moves these routes to a service identity (decision 0012).
//
// The MBD writes these as `turns:begin`; the router reads a colon as a path parameter, so plain path segments are used.

import { Body, Controller, HttpCode, Inject, Param, Patch, Post, Res } from '@nestjs/common';
import { FastifyReply } from 'fastify';
import { Tenant } from '../../chassis/auth';
import { Permission } from '../../chassis/permissions';
import { TenantContext } from '../../chassis/tenant-context';
import { requireUuid } from '../../chassis/validate';
import { parseBegin, parseFinalize } from './conversation.validate';
import { TurnService } from './turn.service';

@Controller('internal/v1')
@Permission('conversation.internal')
export class TurnController {
  constructor(@Inject(TurnService) private readonly turns: TurnService) {}

  /** 201 for a new turn; 200 with `replayed: true` when the same request was already applied. */
  @Post('turns/begin')
  async begin(@Tenant() ctx: TenantContext, @Body() body: unknown, @Res({ passthrough: true }) reply: FastifyReply) {
    const result = await this.turns.begin(ctx, parseBegin(body));
    reply.code(result.replayed ? 200 : 201);
    return result;
  }

  @Post('messages/:messageId/heartbeat')
  @HttpCode(200)
  heartbeat(@Tenant() ctx: TenantContext, @Param('messageId') id: string) {
    return this.turns.heartbeat(ctx, requireUuid(id, 'messageId'));
  }

  @Post('messages/:messageId/request-cancel')
  @HttpCode(200)
  cancel(@Tenant() ctx: TenantContext, @Param('messageId') id: string) {
    return this.turns.requestCancel(ctx, requireUuid(id, 'messageId'));
  }

  /** Finalize: the answer's final content. 200 also when a retried finalize matches what is stored (`replayed`). */
  @Patch('messages/:messageId')
  async finalize(@Tenant() ctx: TenantContext, @Param('messageId') id: string, @Body() body: unknown) {
    const result = await this.turns.finalize(ctx, requireUuid(id, 'messageId'), parseFinalize(body));
    return { ...result.message, replayed: result.replayed };
  }
}
