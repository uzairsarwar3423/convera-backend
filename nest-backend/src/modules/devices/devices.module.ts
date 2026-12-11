import { Module } from '@nestjs/common';
import { DevicesController } from './devices.controller.js';
import { DevicesService } from './devices.service.js';
import { DeviceHmacGuard } from './guards/device-hmac.guard.js';

@Module({
  controllers: [DevicesController],
  providers: [DevicesService, DeviceHmacGuard],
  exports: [DevicesService, DeviceHmacGuard],
})
export class DevicesModule {}
