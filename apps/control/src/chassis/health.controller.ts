import { Controller, Get, Inject } from '@nestjs/common';
import { Public } from './auth';
import { Db } from './db';
import { Problem } from './problem';
import { MODULE_INFO } from '../modules';

@Public()
@Controller('healthz')
export class HealthController {
  constructor(@Inject(Db) private readonly db: Db) {}

  /** Liveness: the process answers. */
  @Get('live')
  live() {
    return { status: 'ok' };
  }

  /** Readiness: this app's own database answers. It never checks other services. */
  @Get('ready')
  async ready() {
    try {
      await this.db.pool.query('SELECT 1');
    } catch {
      throw new Problem(503, 'EUR-API-0503', 'Database is not reachable');
    }
    return { status: 'ok', app: 'eurus-control', modules: MODULE_INFO };
  }
}
