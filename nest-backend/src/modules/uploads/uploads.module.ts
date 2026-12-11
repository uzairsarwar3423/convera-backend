import { Module } from '@nestjs/common';
import { DevicesModule } from '../devices/devices.module.js';
import { StorageModule } from '../storage/storage.module.js';
import { ToolsModule } from '../tools/tools.module.js';
import { UploadsController } from './uploads.controller.js';
import { UploadsService } from './uploads.service.js';

@Module({
  imports: [DevicesModule, ToolsModule, StorageModule],
  controllers: [UploadsController],
  providers: [UploadsService],
  exports: [UploadsService],
})
export class UploadsModule {}
