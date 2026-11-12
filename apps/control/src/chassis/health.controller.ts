import { Controller, Get } from '@nestjs/common';
import { MODULE_INFO } from '../modules';

@Controller('healthz')
export class HealthController {
  /** Liveness: the process answers. */
  @Get('live')
  live() {
    return { status: 'ok' };
  }

  /**
   * Readiness. Will check this app's own stores (PostgreSQL, Redis) once they
   * are wired; it never checks downstream services.
   */
  @Get('ready')
  ready() {
    return { status: 'ok', app: 'eurus-control', modules: MODULE_INFO };
  }
}
