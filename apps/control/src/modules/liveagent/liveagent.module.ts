import { Module } from '@nestjs/common';
import { LiveagentService } from './liveagent.service';

@Module({
  providers: [LiveagentService],
  exports: [LiveagentService],
})
export class LiveagentModule {}
