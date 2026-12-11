import { Body, Controller, Get, HttpCode, HttpStatus, Post, Req, UseGuards } from '@nestjs/common';
import { ApiHeader, ApiOperation, ApiTags } from '@nestjs/swagger';
import { Throttle } from '@nestjs/throttler';
import type { Request } from 'express';
import { okResponse } from '../../common/utils/api-response.util.js';
import { DevicesService } from './devices.service.js';
import { RegisterDeviceDto } from './dto/register-device.dto.js';
import {
  DeviceHmacGuard,
  type DeviceAuthenticatedRequest,
} from './guards/device-hmac.guard.js';

@ApiTags('Devices')
@Controller('devices')
export class DevicesController {
  constructor(private readonly devicesService: DevicesService) {}

  @Post('register')
  @HttpCode(HttpStatus.CREATED)
  @Throttle({ short: { limit: 10, ttl: 60_000 } })
  @ApiOperation({ summary: 'Register an anonymous device identity (no user account required)' })
  async register(@Body() dto: RegisterDeviceDto, @Req() req: Request) {
    const result = await this.devicesService.registerDevice(dto);
    return okResponse(result, req);
  }

  @Get('me')
  @UseGuards(DeviceHmacGuard)
  @ApiOperation({ summary: 'Verify anonymous device HMAC authentication and return device metadata' })
  @ApiHeader({ name: 'X-Device-Id', required: true, description: 'Registered UUIDv4 device ID' })
  @ApiHeader({ name: 'X-Device-Timestamp', required: true, description: 'Current Unix epoch ms' })
  @ApiHeader({
    name: 'X-Device-Signature',
    required: true,
    description: 'HMAC-SHA256 hex signature',
  })
  getCurrentDevice(@Req() req: DeviceAuthenticatedRequest) {
    return okResponse(
      {
        deviceId: req.device?.deviceId,
        platform: req.device?.platform,
        appVersion: req.device?.appVersion,
        lastSeenAt: req.device?.lastSeenAt.toISOString(),
      },
      req,
    );
  }
}
