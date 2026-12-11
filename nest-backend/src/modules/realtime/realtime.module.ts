import { Module } from '@nestjs/common';
import { DevicesModule } from '../devices/devices.module.js';
import { JobsModule } from '../jobs/jobs.module.js';
import { JobEventsSubscriber } from './job-events.subscriber.js';
import { JobsGateway } from './jobs.gateway.js';

@Module({
  imports: [DevicesModule, JobsModule],
  providers: [JobsGateway, JobEventsSubscriber],
  exports: [JobsGateway, JobEventsSubscriber],
})
export class RealtimeModule {}
