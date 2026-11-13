import { Global, Inject, Logger, Module, OnModuleInit } from '@nestjs/common';
import { APP_GUARD } from '@nestjs/core';
import { AuthGuard } from './auth';
import { CONFIG, loadConfig } from './config';
import { Db } from './db';
import { HealthController } from './health.controller';
import { Migrator } from './migrate';
import { ObjectStore } from './objectstore';
import { Outbox } from './outbox';

/** Shared services for every module. Global, so modules use them without importing this module. */
@Global()
@Module({
  controllers: [HealthController],
  providers: [
    { provide: CONFIG, useFactory: () => loadConfig() },
    Db,
    Migrator,
    Outbox,
    ObjectStore,
    { provide: APP_GUARD, useClass: AuthGuard },
  ],
  exports: [CONFIG, Db, Migrator, Outbox, ObjectStore],
})
export class ChassisModule implements OnModuleInit {
  private readonly log = new Logger('Chassis');
  constructor(
    @Inject(Db) private readonly db: Db,
    @Inject(Migrator) private readonly migrator: Migrator,
  ) {}

  async onModuleInit(): Promise<void> {
    await this.migrator.ensurePlatform();
    // Bring every existing tenant up to the current migrations (new modules, new columns).
    const { rows } = await this.db.pool.query('SELECT org_key FROM platform.orgs');
    for (const r of rows) {
      await this.db.transaction((tx) => this.migrator.ensureTenant(tx, r.org_key));
    }
    if (rows.length) this.log.log(`migrations checked for ${rows.length} tenant(s)`);
  }
}
