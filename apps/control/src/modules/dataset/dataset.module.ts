import { Module } from '@nestjs/common';
import { DatasetController } from './dataset.controller';
import { DatasetService } from './dataset.service';
import { DatasetSweeper } from './dataset.sweeper';

@Module({
  controllers: [DatasetController],
  providers: [DatasetService, DatasetSweeper],
  exports: [DatasetService, DatasetSweeper],
})
export class DatasetModule {}
