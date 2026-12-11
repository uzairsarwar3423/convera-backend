import type { Request } from 'express';

export interface ApiSuccessEnvelope<T> {
  success: true;
  data: T;
  meta: {
    requestId: string;
    timestamp: string;
  };
}

export function okResponse<T>(
  data: T,
  req?: Request & { requestId?: string },
): ApiSuccessEnvelope<T> {
  return {
    success: true,
    data,
    meta: {
      requestId: req?.requestId ?? 'req_internal',
      timestamp: new Date().toISOString(),
    },
  };
}
