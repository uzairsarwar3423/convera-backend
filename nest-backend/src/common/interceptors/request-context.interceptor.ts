import {
  CallHandler,
  ExecutionContext,
  Injectable,
  Logger,
  NestInterceptor,
} from '@nestjs/common';
import { randomUUID } from 'node:crypto';
import type { Request, Response } from 'express';
import { Observable, tap } from 'rxjs';
import { redactSensitiveData } from '../utils/redact.util.js';

export interface RequestWithContext extends Request {
  requestId?: string;
}

@Injectable()
export class RequestContextInterceptor implements NestInterceptor {
  private readonly logger = new Logger('HTTP');

  intercept(context: ExecutionContext, next: CallHandler): Observable<unknown> {
    if (context.getType() !== 'http') {
      return next.handle();
    }

    const http = context.switchToHttp();
    const request = http.getRequest<RequestWithContext>();
    const response = http.getResponse<Response>();

    const incomingId = request.header('x-request-id');
    const requestId =
      request.requestId ??
      (incomingId && /^[a-zA-Z0-9_-]{8,64}$/.test(incomingId)
        ? incomingId
        : `req_${randomUUID()}`);

    request.requestId = requestId;
    if (!response.headersSent) {
      response.setHeader('X-Request-Id', requestId);
    }

    const start = Date.now();

    return next.handle().pipe(
      tap({
        next: () => {
          const durationMs = Date.now() - start;
          this.logger.log(
            JSON.stringify(
              redactSensitiveData({
                event: 'http_request',
                requestId,
                method: request.method,
                path: request.originalUrl,
                statusCode: response.statusCode,
                durationMs,
                deviceId: request.header('x-device-id') ?? null,
                headers: {
                  'x-device-signature': request.header('x-device-signature'),
                },
              }),
            ),
          );
        },
      }),
    );
  }
}
