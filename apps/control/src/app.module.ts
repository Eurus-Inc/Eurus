import { Module } from '@nestjs/common';
import { HealthController } from './chassis/health.controller';
import { MODULES } from './modules';

@Module({
  imports: [...MODULES],
  controllers: [HealthController],
})
export class AppModule {}
