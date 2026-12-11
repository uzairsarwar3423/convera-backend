import {
  ArgumentsHost,
  Catch,
  ExceptionFilter,
  HttpException,
  HttpStatus,
  Logger,
} from '@nestjs/common';
import type { Request, Response } from 'express';
import { ERROR_CODES } from '../constants/error-codes.js';
import { redactSensitiveData } from '../utils/redact.util.js';

interface RequestWithId extends Request {
  requestId?: string;
}

@Catch()
export class AllExceptionsFilter implements ExceptionFilter {
  private readonly logger = new Logger(AllExceptionsFilter.name);

  catch(exception: unknown, host: ArgumentsHost): void {
    const ctx = host.switchToHttp();
    const response = ctx.getResponse<Response>();
    const request = ctx.getRequest<RequestWithId>();

    const requestId = request.requestId ?? 'req_unknown';
    const timestamp = new Date().toISOString();

    let statusCode = HttpStatus.INTERNAL_SERVER_ERROR;
    let code: string = ERROR_CODES.INTERNAL_ERROR;
    let message = 'An unexpected internal error occurred.';
    let details: unknown;

    if (exception instanceof HttpException) {
      statusCode = exception.getStatus();
      const res = exception.getResponse();

      if (typeof res === 'string') {
        message = res;
        code = this.mapStatusToCode(statusCode);
      } else if (typeof res === 'object' && res !== null) {
        const obj = res as Record<string, unknown>;
        code = typeof obj.code === 'string' ? obj.code : this.mapStatusToCode(statusCode);
        if (Array.isArray(obj.message)) {
          code = ERROR_CODES.VALIDATION_ERROR;
          message = 'Request validation failed.';
          details = obj.message;
        } else if (typeof obj.message === 'string') {
          message = obj.message;
        }
        if (obj.details !== undefined) {
          details = obj.details;
        }
      }
    } else if (exception instanceof Error) {
      this.logger.error(
        JSON.stringify({
          event: 'unhandled_exception',
          requestId,
          method: request.method,
          path: request.originalUrl,
          error: exception.message,
          stack: exception.stack,
        }),
      );
    }

    if (statusCode >= 400 && statusCode < 500) {
      this.logger.warn(
        JSON.stringify(
          redactSensitiveData({
            event: 'http_client_error',
            requestId,
            method: request.method,
            path: request.originalUrl,
            statusCode,
            code,
            message,
          }),
        ),
      );
    }

    response.status(statusCode).json({
      success: false,
      error: {
        code,
        message,
        statusCode,
        ...(details !== undefined ? { details } : {}),
      },
      meta: {
        requestId,
        timestamp,
      },
    });
  }

  private mapStatusToCode(status: number): string {
    switch (status) {
      case HttpStatus.BAD_REQUEST:
        return ERROR_CODES.VALIDATION_ERROR;
      case HttpStatus.UNAUTHORIZED:
        return ERROR_CODES.INVALID_SIGNATURE;
      case HttpStatus.FORBIDDEN:
        return ERROR_CODES.DEVICE_BLOCKED;
      case HttpStatus.TOO_MANY_REQUESTS:
        return ERROR_CODES.RATE_LIMITED;
      default:
        return ERROR_CODES.INTERNAL_ERROR;
    }
  }
}
