import { ApiProperty } from '@nestjs/swagger';
import { IsIn, IsString, IsUUID, Length, Matches } from 'class-validator';
import type { DevicePlatform } from '../device.repository.js';

export class RegisterDeviceDto {
  @ApiProperty({
    description: 'Client-generated UUIDv4 identifying this app installation',
    example: '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01',
  })
  @IsUUID('4')
  deviceId: string;

  @ApiProperty({
    description: '64-character hex SHA-256 hash derived from device_secret',
    example: '9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08',
  })
  @IsString()
  @Matches(/^[0-9a-fA-F]{64}$/, {
    message: 'secretHash must be a valid 64-character hex SHA-256 digest',
  })
  secretHash: string;

  @ApiProperty({
    enum: ['ios', 'android', 'unknown'],
    example: 'ios',
  })
  @IsIn(['ios', 'android', 'unknown'])
  platform: DevicePlatform;

  @ApiProperty({
    example: '1.0.0',
  })
  @IsString()
  @Length(1, 32)
  appVersion: string;
}
