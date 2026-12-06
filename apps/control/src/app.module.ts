import { Module } from '@nestjs/common';
import { ChassisModule } from './chassis/chassis.module';
import { MODULES } from './modules';

@Module({ imports: [ChassisModule, ...MODULES] })
export class AppModule {}
