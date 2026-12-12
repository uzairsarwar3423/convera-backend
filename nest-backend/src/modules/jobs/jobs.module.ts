import { Module } from '@nestjs/common';
import { DevicesModule } from '../devices/devices.module.js';
import { StorageModule } from '../storage/storage.module.js';
import { ToolsModule } from '../tools/tools.module.js';
import { BullMqJobQueueProducer } from './bullmq-job-queue.producer.js';
import { JOB_QUEUE_PRODUCER } from './job-queue.port.js';
import { JobsController } from './jobs.controller.js';
import { JobsService } from './jobs.service.js';
import { OutputFilesController } from './output-files.controller.js';
import { PreviewPagesController } from './preview-pages.controller.js';

@Module({
  imports: [DevicesModule, ToolsModule, StorageModule],
  controllers: [JobsController, PreviewPagesController, OutputFilesController],
  providers: [
    JobsService,
    BullMqJobQueueProducer,
    {
      provide: JOB_QUEUE_PRODUCER,
      useExisting: BullMqJobQueueProducer,
    },
  ],
  exports: [JobsService, JOB_QUEUE_PRODUCER],
})
export class JobsModule {}
