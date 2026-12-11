import { Inject, Injectable, Logger, OnModuleDestroy, OnModuleInit } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Redis } from 'ioredis';
import { randomUUID } from 'node:crypto';
import type { AppEnv } from '../../config/env.validation.js';
import {
  clearLiveJobProgress,
  setLiveJobProgress,
} from '../jobs/live-progress.store.js';
import { JOB_REPOSITORY, type JobRepository, type JobStage } from '../jobs/job.repository.js';
import {
  FILE_ASSET_REPOSITORY,
  type FileAssetRepository,
} from '../uploads/file-asset.repository.js';
import { JobsGateway } from './jobs.gateway.js';

export const JOB_EVENTS_CHANNEL = 'convera:job-events';

export interface WorkerStageEvent {
  jobId: string;
  deviceId: string;
  stage: JobStage;
  message?: string;
  progress?: number;
  timestamp?: string;
  outputPublicId?: string;
  outputFilename?: string;
  outputExtension?: string;
  outputMimeType?: string;
  outputSizeBytes?: number;
  outputSha256?: string;
  processingDurationMs?: number;
  errorCode?: string;
  errorMessage?: string;
  retryable?: boolean;
}

const ACTIVE_INTERMEDIATE_STAGES = new Set<JobStage>([
  'preparing',
  'processing',
  'converting',
  'compressing',
  'finalizing',
  'uploading_result',
]);

@Injectable()
export class JobEventsSubscriber implements OnModuleInit, OnModuleDestroy {
  private readonly logger = new Logger(JobEventsSubscriber.name);
  private subscriber: Redis | null = null;

  constructor(
    private readonly configService: ConfigService<AppEnv, true>,
    private readonly jobsGateway: JobsGateway,
    @Inject(JOB_REPOSITORY)
    private readonly jobRepo: JobRepository,
    @Inject(FILE_ASSET_REPOSITORY)
    private readonly fileAssetRepo: FileAssetRepository,
  ) {}

  async onModuleInit(): Promise<void> {
    const enabled = this.configService.get('REDIS_ENABLED', { infer: true }) === 'true';
    if (!enabled) {
      return;
    }

    const redisUrl = this.configService.get('REDIS_URL', { infer: true });
    this.subscriber = new Redis(redisUrl, {
      maxRetriesPerRequest: null,
    });

    this.subscriber.on('message', (channel, rawMessage) => {
      if (channel !== JOB_EVENTS_CHANNEL) return;
      void this.handleRawMessage(rawMessage);
    });

    await this.subscriber.subscribe(JOB_EVENTS_CHANNEL);
  }

  async onModuleDestroy(): Promise<void> {
    if (this.subscriber && this.subscriber.status !== 'end') {
      await this.subscriber.unsubscribe(JOB_EVENTS_CHANNEL).catch(() => undefined);
      await this.subscriber.quit().catch(() => {
        this.subscriber?.disconnect();
      });
    }
  }

  async handleRawMessage(rawMessage: string): Promise<void> {
    try {
      const event = JSON.parse(rawMessage) as WorkerStageEvent;
      await this.handleEvent(event);
    } catch (error) {
      this.logger.error(`Failed to process worker event: ${(error as Error).message}`);
    }
  }

  async handleEvent(event: WorkerStageEvent): Promise<void> {
    if (!event.jobId || !event.deviceId || !event.stage) {
      return;
    }

    await this.jobRepo.appendStageEvent(event.jobId, event.stage, event.message);

    if (event.stage === 'completed' && event.outputPublicId) {
      clearLiveJobProgress(event.jobId);
      const now = new Date();
      const retentionHours = this.configService.get('FILE_RETENTION_HOURS', { infer: true });
      const expiresAt = new Date(now.getTime() + retentionHours * 3600 * 1000);
      const outputFileId = randomUUID();
      const outputFilename = event.outputFilename ?? `output${event.outputExtension ?? '.pdf'}`;

      await this.fileAssetRepo.create({
        id: outputFileId,
        deviceId: event.deviceId,
        role: 'output',
        originalFilename: outputFilename,
        sanitizedFilename: outputFilename,
        extension: event.outputExtension ?? '.pdf',
        mimeType: event.outputMimeType ?? 'application/octet-stream',
        sizeBytes: Number(event.outputSizeBytes ?? 1),
        pageCount: null,
        sha256Checksum: event.outputSha256 ?? '',
        cloudinaryPublicId: event.outputPublicId,
        cloudinaryResourceType: 'raw',
        cloudinaryDeliveryType: 'authenticated',
        storageStatus: 'active',
        expiresAt,
        deletedAt: null,
        createdAt: now,
      });

      await this.jobRepo.markCompleted({
        jobId: event.jobId,
        outputFileId,
        outputFilename,
        outputSizeBytes: Number(event.outputSizeBytes ?? 1),
        processingDurationMs: Number(event.processingDurationMs ?? 0),
        completedAt: now,
        expiresAt,
      });

      this.jobsGateway.emitToJob(event.jobId, event.deviceId, 'job:completed', {
        jobId: event.jobId,
        stage: 'completed',
        outputFilename,
        outputSizeBytes: Number(event.outputSizeBytes ?? 1),
        processingDurationMs: Number(event.processingDurationMs ?? 0),
        expiresAt: expiresAt.toISOString(),
      });
      return;
    }

    if (event.stage === 'failed') {
      clearLiveJobProgress(event.jobId);
      await this.jobRepo.markFailed({
        jobId: event.jobId,
        errorCode: event.errorCode ?? 'CONVERSION_FAILED',
        errorMessage: event.errorMessage ?? 'Conversion failed.',
        completedAt: new Date(),
      });
      this.jobsGateway.emitToJob(event.jobId, event.deviceId, 'job:failed', {
        jobId: event.jobId,
        stage: 'failed',
        errorCode: event.errorCode ?? 'CONVERSION_FAILED',
        errorMessage: event.errorMessage ?? 'Conversion failed.',
        retryable: Boolean(event.retryable),
      });
      return;
    }

    if (event.stage === 'cancelled') {
      clearLiveJobProgress(event.jobId);
      const now = new Date();
      await this.jobRepo.markCancelled(event.jobId, now);
      this.jobsGateway.emitToJob(event.jobId, event.deviceId, 'job:cancelled', {
        jobId: event.jobId,
        stage: 'cancelled',
        timestamp: now.toISOString(),
      });
      return;
    }

    if (ACTIVE_INTERMEDIATE_STAGES.has(event.stage)) {
      if (typeof event.progress === 'number' && Number.isFinite(event.progress)) {
        setLiveJobProgress(event.jobId, event.progress);
      }
      await this.jobRepo.updateStage(event.jobId, event.stage, 'processing');
      this.jobsGateway.emitToJob(event.jobId, event.deviceId, 'job:stage', {
        jobId: event.jobId,
        stage: event.stage,
        message: event.message ?? `Stage: ${event.stage}`,
        ...(typeof event.progress === 'number' ? { progress: Math.round(event.progress) } : {}),
        timestamp: event.timestamp ?? new Date().toISOString(),
      });
    }
  }
}
