// HTTP layer for organisations. Thin on purpose: check the input, call the service.

import { Body, Controller, Get, Inject, Post } from '@nestjs/common';
import { Tenant } from '../../chassis/auth';
import { Permission } from '../../chassis/permissions';
import { TenantContext } from '../../chassis/tenant-context';
import { parseObject } from '../../chassis/validate';
import { TenantService } from './tenant.service';

@Controller('api/v1/orgs')
export class TenantController {
  constructor(@Inject(TenantService) private readonly service: TenantService) {}

  /** Only a platform administrator can create organisations. */
  @Post()
  @Permission('org.create')
  create(@Body() body: unknown) {
    const input = parseObject<{ name: string; orgKey?: string }>(body, {
      name: { type: 'string', required: true, min: 2, max: 120 },
      orgKey: { type: 'string', pattern: /^[a-z0-9]{3,32}$/ },
    });
    return this.service.create(input.name, input.orgKey);
  }

  /** Any signed-in tenant user. The organisation is the token's own; there is no way to ask for another. */
  @Get('current')
  @Permission('org.read')
  current(@Tenant() ctx: TenantContext) {
    return this.service.current(ctx);
  }
}
