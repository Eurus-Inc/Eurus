import { Controller, Get, Inject } from '@nestjs/common';
import { Public } from './auth';
import { Db } from './db';
import { Problem } from './problem';
import { MODULE_INFO } from '../modules';

/** Endpoints for the platform that runs the app (Docker, Kubernetes, a load balancer). They carry no tenant data. */
@Public()
@Controller('healthz')
export class HealthController {
  constructor(@Inject(Db) private readonly db: Db) {}

  /** Liveness: "the process is running". If this fails the platform restarts the app. */
  @Get('live')
  live() {
    return { status: 'ok' };
  }

  /**
   * Readiness: "the app can serve requests". If this fails the platform stops sending it traffic but does
   * not restart it. It checks only this app's own database, never other services, so one service being
   * down cannot make every service look down.
   */
  @Get('ready')
  async ready() {
    try {
      await this.db.pool.query('SELECT 1');
    } catch {
      // The real error may include the host or user name, so the client gets a fixed message.
      throw new Problem(503, 'EUR-API-0503', 'Database is not reachable');
    }
    return { status: 'ok', app: 'eurus-control', modules: MODULE_INFO };
  }
}
