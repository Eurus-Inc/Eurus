import { Module } from '@nestjs/common';
import { DatasetModule } from '../dataset';
import { ConversationController, ConversationInternalController } from './conversation.controller';
import { ConversationService } from './conversation.service';

@Module({
  imports: [DatasetModule],
  controllers: [ConversationController, ConversationInternalController],
  providers: [ConversationService],
  exports: [ConversationService],
})
export class ConversationModule {}
