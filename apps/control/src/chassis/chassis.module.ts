import { Global, Inject, Module, OnModuleInit } from '@nestjs/common';
import { APP_GUARD } from '@nestjs/core';
import { AuthGuard } from './auth';
import { CONFIG, loadConfig } from './config';
import { Db } from './db';
import { HealthController } from './health.controller';
import { Migrator } from './migrate';

/**
 * The shared base every module builds on: settings, database access, migrations, health checks.
 * It is @Global, so a module can ask for Db or Config without importing this module itself.
 */
@Global()
@Module({
  controllers: [HealthController],
  providers: [
    { provide: CONFIG, useFactory: () => loadConfig() },
    Db,
    Migrator,
    // APP_GUARD puts the guard in front of EVERY route. A route is open only if it says @Public().
    { provide: APP_GUARD, useClass: AuthGuard },
  ],
  exports: [CONFIG, Db, Migrator],
})
export class ChassisModule implements OnModuleInit {
  constructor(@Inject(Migrator) private readonly migrator: Migrator) {}

  /** Runs once at start-up. If the database is unreachable the app fails here, loudly, instead of serving errors. */
  async onModuleInit(): Promise<void> {
    await this.migrator.ensurePlatform();
  }
}
