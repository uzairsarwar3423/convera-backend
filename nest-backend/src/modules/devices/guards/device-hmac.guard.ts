import { CanActivate, ExecutionContext, Injectable } from '@nestjs/common';
import type { Request } from 'express';
import { DevicesService, type AuthenticatedDevice } from '../devices.service.js';

export interface DeviceAuthenticatedRequest extends Request {
  rawBody?: Buffer;
  device?: AuthenticatedDevice;
  requestId?: string;
}

/**
 * Verifies anonymous device ownership via HMAC-SHA256 headers:
 * - X-Device-Id (UUIDv4)
 * - X-Device-Timestamp (Unix ms)
 * - X-Device-Signature (HMAC-SHA256 hex of METHOD\nPATH\nTIMESTAMP\nSHA256(rawBody))
 *
 * Note: For multipart/form-data uploads, rawBody is treated as empty bytes
 * so mobile clients do not have to double-buffer large files before streaming.
 */
@Injectable()
export class DeviceHmacGuard implements CanActivate {
  constructor(private readonly devicesService: DevicesService) {}

  async canActivate(context: ExecutionContext): Promise<boolean> {
    const request = context.switchToHttp().getRequest<DeviceAuthenticatedRequest>();
    const isMultipart = Boolean(request.is('multipart/form-data'));

    const authenticated = await this.devicesService.verifyHmacRequest({
      deviceId: request.header('x-device-id'),
      timestampHeader: request.header('x-device-timestamp'),
      signatureHeader: request.header('x-device-signature'),
      method: request.method,
      path: request.originalUrl,
      rawBody: isMultipart ? Buffer.alloc(0) : request.rawBody,
    });

    request.device = authenticated;
    return true;
  }
}
