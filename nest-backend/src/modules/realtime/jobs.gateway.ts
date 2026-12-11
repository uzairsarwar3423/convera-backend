import { Logger } from '@nestjs/common';
import {
  ConnectedSocket,
  MessageBody,
  OnGatewayConnection,
  OnGatewayDisconnect,
  SubscribeMessage,
  WebSocketGateway,
  WebSocketServer,
} from '@nestjs/websockets';
import type { Server, Socket } from 'socket.io';
import { DevicesService } from '../devices/devices.service.js';
import type { ConversionJobRecord } from '../jobs/job.repository.js';
import { JobsService } from '../jobs/jobs.service.js';

interface SubscribePayload {
  jobId?: string;
}

@WebSocketGateway({
  namespace: '/jobs',
  transports: ['websocket'],
  cors: {
    origin: '*',
  },
})
export class JobsGateway implements OnGatewayConnection, OnGatewayDisconnect {
  private readonly logger = new Logger(JobsGateway.name);

  @WebSocketServer()
  server!: Server;

  constructor(
    private readonly devicesService: DevicesService,
    private readonly jobsService: JobsService,
  ) {}

  async handleConnection(client: Socket): Promise<void> {
    try {
      const auth = (client.handshake.auth ?? {}) as Record<string, unknown>;
      const verified = await this.devicesService.verifyHmacRequest({
        deviceId: typeof auth.deviceId === 'string' ? auth.deviceId : undefined,
        timestampHeader:
          typeof auth.timestamp === 'string' || typeof auth.timestamp === 'number'
            ? String(auth.timestamp)
            : undefined,
        signatureHeader: typeof auth.signature === 'string' ? auth.signature : undefined,
        method: 'WS',
        path: '/jobs',
        rawBody: Buffer.alloc(0),
      });

      client.data.deviceId = verified.deviceId;
      await client.join(`device:${verified.deviceId}`);
    } catch (error) {
      this.logger.warn(
        `WebSocket handshake rejected for ${client.id}: ${(error as Error).message}`,
      );
      client.emit('auth:error', {
        code: 'INVALID_SIGNATURE',
        message: 'WebSocket authentication failed.',
      });
      client.disconnect(true);
    }
  }

  handleDisconnect(client: Socket): void {
    this.logger.debug(`Socket disconnected: ${client.id}`);
  }

  @SubscribeMessage('job:subscribe')
  async handleSubscribe(
    @ConnectedSocket() client: Socket,
    @MessageBody() payload: SubscribePayload,
  ) {
    const deviceId = client.data.deviceId as string | undefined;
    const jobId = payload?.jobId;
    if (!deviceId || !jobId || typeof jobId !== 'string') {
      return { ok: false, error: 'Missing jobId or unauthenticated socket.' };
    }

    try {
      const job = await this.jobsService.requireOwnedJob(deviceId, jobId);
      await client.join(`job:${jobId}`);
      this.emitSnapshotToSocket(client, job);
      return { ok: true, jobId };
    } catch (error) {
      return { ok: false, error: (error as Error).message };
    }
  }

  @SubscribeMessage('job:unsubscribe')
  async handleUnsubscribe(
    @ConnectedSocket() client: Socket,
    @MessageBody() payload: SubscribePayload,
  ) {
    if (payload?.jobId && typeof payload.jobId === 'string') {
      await client.leave(`job:${payload.jobId}`);
    }
    return { ok: true };
  }

  emitToJob(jobId: string, deviceId: string, event: string, payload: Record<string, unknown>): void {
    if (!this.server) return;
    this.server.to(`job:${jobId}`).to(`device:${deviceId}`).emit(event, payload);
  }

  private emitSnapshotToSocket(client: Socket, job: ConversionJobRecord): void {
    if (job.status === 'completed') {
      client.emit('job:completed', {
        jobId: job.id,
        stage: 'completed',
        outputFilename: job.outputFilename,
        outputSizeBytes: job.outputSizeBytes,
        processingDurationMs: job.processingDurationMs,
        expiresAt: job.expiresAt.toISOString(),
      });
      return;
    }
    if (job.status === 'failed') {
      client.emit('job:failed', {
        jobId: job.id,
        stage: 'failed',
        errorCode: job.errorCode,
        errorMessage: job.errorMessage,
        retryable: job.toolId !== 'protect-pdf',
      });
      return;
    }
    if (job.status === 'cancelled') {
      client.emit('job:cancelled', {
        jobId: job.id,
        stage: 'cancelled',
        timestamp: (job.completedAt ?? new Date()).toISOString(),
      });
      return;
    }
    client.emit('job:stage', {
      jobId: job.id,
      stage: job.currentStage,
      message: `Job is currently ${job.currentStage}.`,
      timestamp: new Date().toISOString(),
    });
  }
}
