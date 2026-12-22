import { Global, Inject, Logger, Module, OnModuleInit } from '@nestjs/common';
import { APP_GUARD, APP_INTERCEPTOR } from '@nestjs/core';
import { AuthGuard } from './auth';
import { CONFIG, loadConfig } from './config';
import { Db } from './db';
import { HealthController } from './health.controller';
import { Lifecycle } from './lifecycle';
import { Migrator } from './migrate';
import { LocalDiskObjectStore, ObjectStore } from './objectstore';
import { Outbox } from './outbox';
import { QueryParamsInterceptor } from './query-params';

/**
 * The shared base every module builds on: settings, database access, migrations, the outbox, file storage, health checks.
 * It is @Global, so a module can ask for Db or Config without importing this module itself.
 */
@Global()
@Module({
  controllers: [HealthController],
  providers: [
    { provide: CONFIG, useFactory: () => loadConfig() },
    Db,
    Lifecycle,
    Migrator,
    Outbox,
    // Modules ask for ObjectStore; which implementation sits behind it is decided here, in one place.
    { provide: ObjectStore, useClass: LocalDiskObjectStore },
    // APP_GUARD puts the guard in front of EVERY route. A route is open only if it says @Public().
    { provide: APP_GUARD, useClass: AuthGuard },
    // Every route refuses query parameters it did not declare with @QueryParams (see query-params.ts).
    { provide: APP_INTERCEPTOR, useClass: QueryParamsInterceptor },
  ],
  exports: [CONFIG, Db, Lifecycle, Migrator, Outbox, ObjectStore],
})
export class ChassisModule implements OnModuleInit {
  private readonly log = new Logger('Chassis');

  constructor(@Inject(Migrator) private readonly migrator: Migrator) {}

  /**
   * Runs once at start-up, before the server listens. If the database is unreachable the app fails here, loudly,
   * instead of serving errors. A single tenant that fails to migrate does NOT stop start-up (decision D-1l): it is
   * logged, reported in the readiness details, and its requests get 503 until fixed.
   */
  async onModuleInit(): Promise<void> {
    await this.migrator.ensurePlatform();
    // A tenant created before a module got its tables would otherwise never receive them. Migrations that already
    // ran are skipped, so this is cheap when nothing changed.
    const { checked, failed } = await this.migrator.migrateAllTenants();
    if (checked) this.log.log(`migrations checked for ${checked} tenant(s), ${failed} failed`);
  }
}
