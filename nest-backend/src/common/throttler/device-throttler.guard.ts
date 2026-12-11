import { ExecutionContext, HttpException, HttpStatus, Injectable } from '@nestjs/common';
import { ThrottlerGuard, type ThrottlerLimitDetail } from '@nestjs/throttler';
import type { Request, Response } from 'express';
import { ERROR_CODES } from '../constants/error-codes.js';

const UUID_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

@Injectable()
export class DeviceAwareThrottlerGuard extends ThrottlerGuard {
  override async canActivate(context: ExecutionContext): Promise<boolean> {
    if (context.getType() !== 'http') {
      return true;
    }
    return super.canActivate(context);
  }

  protected override async getTracker(req: Record<string, unknown>): Promise<string> {
    const request = req as unknown as Request;
    const deviceId = request.header('x-device-id');
    const ip = request.ip ?? request.socket?.remoteAddress ?? 'unknown';

    if (deviceId && UUID_REGEX.test(deviceId)) {
      return `device:${deviceId}:${ip}`;
    }
    return `ip:${ip}`;
  }

  protected override async throwThrottlingException(
    context: ExecutionContext,
    throttlerLimitDetail: ThrottlerLimitDetail,
  ): Promise<void> {
    const response = context.switchToHttp().getResponse<Response>();
    const retryAfter = Math.max(1, throttlerLimitDetail.timeToExpire);
    response.setHeader('Retry-After', String(retryAfter));

    throw new HttpException(
      {
        code: ERROR_CODES.RATE_LIMITED,
        message: 'Rate limit exceeded. Please retry after the cooldown period.',
        details: {
          retryAfterSeconds: retryAfter,
          limit: throttlerLimitDetail.limit,
        },
      },
      HttpStatus.TOO_MANY_REQUESTS,
    );
  }
}
