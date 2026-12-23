import { Module } from '@nestjs/common';
import { DatasetModule } from '../dataset';
import { ConversationController, ConversationSettingsController, FeedbackController } from './conversation.controller';
import { ConversationEvents } from './conversation.events';
import { ConversationRepository } from './conversation.repository';
import { ConversationService } from './conversation.service';
import { ConversationSweeper } from './conversation.sweeper';
import { TurnController } from './turn.controller';
import { TurnService } from './turn.service';

// The dataset module is imported only for its public DatasetService.existingIds (checking dataset ids on create).
@Module({
  imports: [DatasetModule],
  controllers: [ConversationController, FeedbackController, ConversationSettingsController, TurnController],
  providers: [ConversationRepository, ConversationEvents, ConversationService, TurnService, ConversationSweeper],
  exports: [ConversationService, TurnService, ConversationSweeper],
})
export class ConversationModule {}
