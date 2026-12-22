// Endpoints for the platform that runs the app (Docker, Kubernetes, a load balancer). They carry no tenant data.
//
//   GET /healthz/live           "the process is running"          public, checks nothing on purpose
//   GET /healthz/ready          "send me traffic"                 public, answers only {status}
//   GET /healthz/ready/details  modules, pool, failed tenants,     PlatformAdmin only (decision D-1i)
//                               outbox backlog
//
// The public readiness answer is deliberately bare: the module list, versions and pool numbers help an attacker map
// the system, so they moved behind a platform token (LiteLLM does the same).

import { Controller, Get, Inject, Logger } from '@nestjs/common';
import { Public } from './auth';
import { Permission } from './permissions';
import { Db } from './db';
import { Lifecycle } from './lifecycle';
import { Migrator } from './migrate';
import { Outbox } from './outbox';
import { Problem } from './problem';
import { MODULE_INFO } from '../modules';

/** Callers have had to queue for a database connection for this long before readiness reports "saturated". */
export const SATURATION_WINDOW_MS = 10_000;

/**
 * Tracks whether the connection pool has been saturated (callers waiting for a free connection) for a sustained
 * period (review item S6, Onyx's readiness idea). A short burst of waiting is normal; ten seconds of it means this
 * instance cannot keep up, and the load balancer should send traffic elsewhere until it recovers.
 */
export class SaturationWatch {
  private since: number | null = null;
  private reported = false;
  private readonly log = new Logger('Health');

  constructor(private readonly now: () => number = Date.now) {}

  /** Feeds one observation of the number of waiting callers; returns true if saturated for the whole window. */
  observe(waiting: number): boolean {
    if (waiting === 0) {
      if (this.reported) this.log.warn('database pool is no longer saturated');
      this.since = null;
      this.reported = false;
      return false;
    }
    this.since ??= this.now();
    const saturated = this.now() - this.since >= SATURATION_WINDOW_MS;
    // Logged once when it starts, not on every probe, so a long incident does not flood the log.
    if (saturated && !this.reported) {
      this.reported = true;
      this.log.warn(`database pool saturated: callers have waited for a connection for ${SATURATION_WINDOW_MS / 1000}s`);
    }
    return saturated;
  }
}

@Controller('healthz')
export class HealthController {
  /** Replaceable by tests, which give it a fake clock. */
  saturation = new SaturationWatch();

  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(Lifecycle) private readonly lifecycle: Lifecycle,
    @Inject(Migrator) private readonly migrator: Migrator,
    @Inject(Outbox) private readonly outbox: Outbox,
  ) {}

  /**
   * Liveness: "the process is running". If this fails the platform RESTARTS the app, so it checks nothing that a
   * restart would not fix (a slow database is not fixed by restarting us; it would only add load).
   */
  @Public()
  @Get('live')
  live() {
    return { status: 'ok' };
  }

  /**
   * Readiness: "the app can serve requests". If this fails the platform stops sending it traffic but does not
   * restart it. It checks only this app's own database, never other services, so one service being down cannot make
   * every service look down. It also says "not ready" while shutting down and while the pool is saturated.
   */
  @Public()
  @Get('ready')
  async ready() {
    await this.check();
    return { status: 'ok' };
  }

  /** The same checks, plus what an operator needs to diagnose a problem. Platform administrators only. */
  @Permission('platform.readiness.read')
  @Get('ready/details')
  async details() {
    await this.check();
    return {
      status: 'ok',
      app: 'eurus-control',
      modules: MODULE_INFO,
      pool: this.db.stats(),
      tenantsUnavailable: this.migrator.failures(),
      // Pending and parked events per consumer (review B3). A parked event means a document may be stuck until a
      // person looks; unpark it with `npm run outbox:unpark -- <consumer> <eventId>`.
      outbox: await this.outbox.backlog(),
    };
  }

  private async check(): Promise<void> {
    if (this.lifecycle.draining) throw new Problem(503, 'EUR-API-0503', 'Shutting down');
    try {
      await this.db.ping();
    } catch {
      // The real error may include the host or user name, so the client gets a fixed message.
      throw new Problem(503, 'EUR-API-0503', 'Database is not reachable');
    }
    if (this.saturation.observe(this.db.stats().waiting)) throw new Problem(503, 'EUR-API-0503', 'Database connections are saturated');
  }
}
