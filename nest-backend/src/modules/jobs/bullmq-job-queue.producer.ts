import { randomUUID } from 'node:crypto';
import { Injectable, OnModuleDestroy, ServiceUnavailableException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Queue } from 'bullmq';
import { Redis } from 'ioredis';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import type { AppEnv } from '../../config/env.validation.js';
import type { WorkerQueueName } from '../tools/tools.registry.js';
import type {
  EnqueueConversionPayload,
  EnqueuePreviewPayload,
  JobQueueProducer,
  PreviewManifestRecord,
  PreviewRenderReply,
} from './job-queue.port.js';

const QUEUE_NAMES: readonly WorkerQueueName[] = [
  'convert-fast',
  'convert-office',
  'convert-heavy',
];

@Injectable()
export class BullMqJobQueueProducer implements JobQueueProducer, OnModuleDestroy {
  private readonly enabled: boolean;
  private readonly redis: Redis | null = null;
  private readonly queues = new Map<WorkerQueueName, Queue>();
  private readonly inFlightPreviews = new Map<string, Promise<PreviewRenderReply>>();

  constructor(private readonly configService: ConfigService<AppEnv, true>) {
    this.enabled = this.configService.get('REDIS_ENABLED', { infer: true }) === 'true';
    if (!this.enabled) {
      return;
    }

    const redisUrl = this.configService.get('REDIS_URL', { infer: true });
    this.redis = new Redis(redisUrl, {
      maxRetriesPerRequest: null,
      lazyConnect: true,
    });

    const parsedUrl = new URL(redisUrl);
    const connectionOpts = {
      host: parsedUrl.hostname,
      port: Number(parsedUrl.port || 6379),
      ...(parsedUrl.username ? { username: decodeURIComponent(parsedUrl.username) } : {}),
      ...(parsedUrl.password ? { password: decodeURIComponent(parsedUrl.password) } : {}),
      ...(parsedUrl.protocol === 'rediss:' ? { tls: {} } : {}),
    };

    for (const queueName of QUEUE_NAMES) {
      this.queues.set(
        queueName,
        new Queue(queueName, {
          connection: connectionOpts,
          defaultJobOptions: {
            attempts: 3,
            backoff: { type: 'exponential', delay: 2000 },
            removeOnComplete: { age: 3600, count: 1000 },
            removeOnFail: { age: 86400, count: 1000 },
          },
        }),
      );
    }
  }

  async enqueueConversion(payload: EnqueueConversionPayload): Promise<void> {
    const queue = this.getQueueOrThrow(payload.queue);
    await queue.add(
      payload.toolId,
      {
        jobId: payload.jobId,
        deviceId: payload.deviceId,
        toolId: payload.toolId,
        inputs: payload.inputs,
        options: payload.options,
        encryptedSecrets: payload.encryptedSecrets,
      },
      {
        jobId: payload.jobId,
      },
    );
  }

  async removeQueuedJob(queueName: WorkerQueueName, jobId: string): Promise<boolean> {
    const queue = this.getQueueOrThrow(queueName);
    const job = await queue.getJob(jobId);
    if (!job) {
      return false;
    }
    const state = await job.getState();
    if (state === 'waiting' || state === 'delayed' || state === 'prioritized') {
      await job.remove();
      return true;
    }
    return false;
  }

  async markCancellationFlag(jobId: string, ttlSeconds = 300): Promise<void> {
    const redis = this.getRedisOrThrow();
    await redis.set(`convera:cancel:${jobId}`, '1', 'EX', ttlSeconds);
  }

  async getIdempotentJobId(deviceId: string, idempotencyKey: string): Promise<string | null> {
    if (!this.redis) return null;
    return this.redis.get(`convera:idemp:${deviceId}:${idempotencyKey}`);
  }

  async setIdempotentJobId(
    deviceId: string,
    idempotencyKey: string,
    jobId: string,
    ttlSeconds = 600,
  ): Promise<void> {
    if (!this.redis) return;
    await this.redis.set(`convera:idemp:${deviceId}:${idempotencyKey}`, jobId, 'EX', ttlSeconds, 'NX');
  }

  async getCachedPreviewManifest(jobId: string): Promise<PreviewManifestRecord | null> {
    if (!this.redis) return null;
    const raw = await this.redis.get(`convera:preview:v2:manifest:${jobId}`);
    if (!raw) return null;
    try {
      return JSON.parse(raw) as PreviewManifestRecord;
    } catch {
      return null;
    }
  }

  async getPreviewPageBytes(jobId: string, pageNumber: number): Promise<Buffer | null> {
    if (!this.redis) return null;
    return this.redis.getBuffer(`convera:preview:v2:bytes:${jobId}:${pageNumber}`);
  }

  async hasCachedOutputBytes(jobId: string): Promise<boolean> {
    if (!this.redis) return false;
    const count = await this.redis.exists(`convera:output:v1:bytes:${jobId}`);
    return count > 0;
  }

  async getOutputFileBytes(jobId: string): Promise<Buffer | null> {
    if (!this.redis) return null;
    return this.redis.getBuffer(`convera:output:v1:bytes:${jobId}`);
  }

  async setOutputFileBytes(jobId: string, bytes: Buffer, ttlSeconds = 1800): Promise<void> {
    if (!this.redis || bytes.byteLength === 0 || bytes.byteLength > 12 * 1024 * 1024) {
      return;
    }
    await this.redis.set(`convera:output:v1:bytes:${jobId}`, bytes, 'EX', ttlSeconds);
  }

  async deleteOutputFileCache(jobId: string): Promise<void> {
    if (!this.redis) return;
    await this.redis.unlink(`convera:output:v1:bytes:${jobId}`);
  }

  async deletePreviewManifest(jobId: string): Promise<string[]> {
    if (!this.redis) return [];
    const manifestKey = `convera:preview:v2:manifest:${jobId}`;
    const raw = await this.redis.get(manifestKey);
    const delKeys = [manifestKey];
    for (let p = 1; p <= 200; p += 1) {
      delKeys.push(`convera:preview:v2:bytes:${jobId}:${p}`);
    }
    await this.redis.unlink(...delKeys);
    if (!raw) return [];
    try {
      const parsed = JSON.parse(raw) as PreviewManifestRecord;
      return parsed.pages.map((p) => p.publicId).filter((pid): pid is string => Boolean(pid));
    } catch {
      return [];
    }
  }

  async renderPreviewAndWait(
    payload: EnqueuePreviewPayload,
    timeoutSeconds = 42,
  ): Promise<PreviewRenderReply> {
    const fromP = payload.fromPage ?? 1;
    const toP = payload.toPage ?? payload.uptoPages ?? 10;
    const flightKey = `${payload.jobId}:${fromP}:${toP}:${payload.encryptedPassword ? 'pwd' : 'open'}`;
    const existing = this.inFlightPreviews.get(flightKey);
    if (existing) {
      return existing;
    }

    const work = this.dispatchAndAwaitPreview(payload, timeoutSeconds).finally(() => {
      this.inFlightPreviews.delete(flightKey);
    });
    this.inFlightPreviews.set(flightKey, work);
    return work;
  }

  private async dispatchAndAwaitPreview(
    payload: EnqueuePreviewPayload,
    timeoutSeconds: number,
  ): Promise<PreviewRenderReply> {
    const queue = this.getQueueOrThrow(payload.queue);
    const redis = this.getRedisOrThrow();
    const replyKey = `convera:preview:reply:${payload.jobId}:${randomUUID()}`;
    const manifestKey = `convera:preview:v2:manifest:${payload.jobId}`;
    const fromPage = payload.fromPage ?? 1;
    const toPage = payload.toPage ?? payload.uptoPages ?? 10;

    await queue.add(
      'preview_render',
      {
        kind: 'preview_render',
        jobId: payload.jobId,
        deviceId: payload.deviceId,
        extension: payload.extension,
        signedUrl: payload.signedUrl,
        fromPage,
        toPage,
        uptoPages: toPage,
        replyKey,
        manifestKey,
        ...(payload.encryptedPassword ? { encryptedPassword: payload.encryptedPassword } : {}),
      },
      {
        jobId: `preview_${payload.jobId}_${randomUUID().slice(0, 8)}`,
        attempts: 1,
        removeOnComplete: true,
        removeOnFail: true,
      },
    );

    const blocker = redis.duplicate();
    try {
      const result = await blocker.blpop(replyKey, timeoutSeconds);
      if (!result || result.length < 2) {
        return {
          ok: false,
          errorCode: 'PREVIEW_TIMEOUT',
          message: 'Timed out rendering document preview.',
        };
      }
      return JSON.parse(result[1]) as PreviewRenderReply;
    } finally {
      await blocker.quit().catch(() => blocker.disconnect());
    }
  }

  async onModuleDestroy(): Promise<void> {
    for (const queue of this.queues.values()) {
      await queue.close().catch(() => undefined);
    }
    if (this.redis && this.redis.status !== 'end') {
      await this.redis.quit().catch(() => {
        this.redis?.disconnect();
      });
    }
  }

  private getQueueOrThrow(queueName: WorkerQueueName): Queue {
    const queue = this.queues.get(queueName);
    if (!this.enabled || !queue) {
      throw new ServiceUnavailableException({
        code: ERROR_CODES.QUEUE_UNAVAILABLE,
        message: 'Job queue service is disabled or unavailable.',
      });
    }
    return queue;
  }

  private getRedisOrThrow(): Redis {
    if (!this.enabled || !this.redis) {
      throw new ServiceUnavailableException({
        code: ERROR_CODES.QUEUE_UNAVAILABLE,
        message: 'Redis queue connection is disabled or unavailable.',
      });
    }
    return this.redis;
  }
}
