import {
  BadRequestException,
  ConflictException,
  ForbiddenException,
  GoneException,
  Inject,
  Injectable,
  NotFoundException,
  ServiceUnavailableException,
  UnprocessableEntityException,
} from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { createHmac, randomUUID, timingSafeEqual } from 'node:crypto';
import { extname } from 'node:path';
import { PassThrough, Readable } from 'node:stream';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { encryptAesGcm } from '../../common/crypto/aes-gcm.util.js';
import type { AppEnv } from '../../config/env.validation.js';
import type { WorkerQueueName } from '../tools/tools.registry.js';
import { getLiveJobProgress } from './live-progress.store.js';
import { STORAGE_PROVIDER, type StorageProvider } from '../storage/storage.interface.js';
import { ToolsService } from '../tools/tools.service.js';
import {
  FILE_ASSET_REPOSITORY,
  type FileAssetRecord,
  type FileAssetRepository,
} from '../uploads/file-asset.repository.js';
import type { CreateJobDto } from './dto/create-job.dto.js';
import { validateAndSanitizeJobOptions } from './job-options.validator.js';
import {
  JOB_QUEUE_PRODUCER,
  type JobQueueProducer,
  type PreviewManifestRecord,
} from './job-queue.port.js';
import {
  JOB_REPOSITORY,
  type ConversionJobRecord,
  type JobRepository,
  type JobStatus,
} from './job.repository.js';

@Injectable()
export class JobsService {
  constructor(
    private readonly toolsService: ToolsService,
    private readonly configService: ConfigService<AppEnv, true>,
    @Inject(JOB_REPOSITORY)
    private readonly jobRepo: JobRepository,
    @Inject(FILE_ASSET_REPOSITORY)
    private readonly fileAssetRepo: FileAssetRepository,
    @Inject(STORAGE_PROVIDER)
    private readonly storageProvider: StorageProvider,
    @Inject(JOB_QUEUE_PRODUCER)
    private readonly queueProducer: JobQueueProducer,
  ) {}

  async createJob(deviceId: string, dto: CreateJobDto, idempotencyKey?: string) {
    if (idempotencyKey) {
      const existingId = await this.queueProducer.getIdempotentJobId(deviceId, idempotencyKey);
      if (existingId) {
        const existingJob = await this.jobRepo.findById(existingId);
        if (existingJob && existingJob.deviceId === deviceId) {
          return this.toQueuedSummary(existingJob);
        }
      }
    }

    const tool = this.toolsService.getToolById(dto.toolId);
    if (dto.inputFileIds.length < tool.minFiles || dto.inputFileIds.length > tool.maxFiles) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: `Tool "${tool.id}" requires between ${tool.minFiles} and ${tool.maxFiles} input file(s).`,
      });
    }

    const uniqueIds = new Set(dto.inputFileIds);
    if (uniqueIds.size !== dto.inputFileIds.length) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: 'Duplicate inputFileIds are not permitted in a single job.',
      });
    }

    const assets = await this.loadAndVerifyOwnedInputs(deviceId, dto.inputFileIds, tool.acceptedExtensions);

    const encKey = this.configService.get('JOB_PAYLOAD_ENCRYPTION_KEY', { infer: true });
    const { sanitizedOptions, workerOptions, encryptedSecrets } = validateAndSanitizeJobOptions(
      tool.id,
      dto.options,
      encKey,
    );

    const jobId = randomUUID();
    const now = new Date();
    const retentionHours = this.configService.get('FILE_RETENTION_HOURS', { infer: true });
    const expiresAt = new Date(now.getTime() + retentionHours * 3600 * 1000);
    const totalBytes = assets.reduce((sum, a) => sum + a.sizeBytes, 0);

    const record: ConversionJobRecord = {
      id: jobId,
      deviceId,
      toolId: tool.id,
      status: 'queued',
      currentStage: 'queued',
      sanitizedOptions,
      inputFileIds: assets.map((a) => a.id),
      originalFilename: assets[0].sanitizedFilename,
      inputSizeBytes: totalBytes,
      outputFileId: null,
      outputFilename: null,
      outputSizeBytes: null,
      errorCode: null,
      errorMessage: null,
      retryCount: 0,
      processingDurationMs: null,
      queuedAt: now,
      startedAt: null,
      completedAt: null,
      expiresAt,
      createdAt: now,
    };

    await this.jobRepo.create(record);

    const workerInputs = assets.map((asset) => ({
      fileId: asset.id,
      filename: asset.sanitizedFilename,
      extension: asset.extension,
      signedUrl: this.storageProvider.getSignedDownloadUrl({
        publicId: asset.cloudinaryPublicId,
        ttlSeconds: 600,
        attachment: false,
      }),
    }));

    try {
      await Promise.all([
        this.jobRepo.appendStageEvent(jobId, 'queued', 'Conversion job queued.'),
        this.queueProducer.enqueueConversion({
          queue: tool.queue,
          jobId,
          deviceId,
          toolId: tool.id,
          inputs: workerInputs,
          options: workerOptions,
          encryptedSecrets,
        }),
        ...(idempotencyKey
          ? [this.queueProducer.setIdempotentJobId(deviceId, idempotencyKey, jobId, 600)]
          : []),
      ]);
    } catch (error) {
      await this.jobRepo.markFailed({
        jobId,
        errorCode: ERROR_CODES.QUEUE_UNAVAILABLE,
        errorMessage: 'Failed to enqueue conversion job.',
        completedAt: new Date(),
      });
      throw error;
    }

    return this.toQueuedSummary(record);
  }

  async getJob(deviceId: string, jobId: string) {
    const job = await this.requireOwnedJob(deviceId, jobId);
    return this.toDetailView(job);
  }

  async listJobs(deviceId: string, opts: { limit: number; cursor?: Date; status?: JobStatus }) {
    const rows = await this.jobRepo.listByDevice({
      deviceId,
      limit: opts.limit + 1,
      cursor: opts.cursor,
      status: opts.status,
    });
    const hasMore = rows.length > opts.limit;
    const items = (hasMore ? rows.slice(0, opts.limit) : rows).map((j) => this.toDetailView(j));
    const nextCursor = hasMore ? items[items.length - 1]?.createdAt ?? null : null;

    return { items, nextCursor };
  }

  async getDownloadInfo(deviceId: string, jobId: string, publicApiBaseUrl?: string) {
    const job = await this.requireOwnedJob(deviceId, jobId);
    if (job.status === 'expired') {
      throw new GoneException({
        code: ERROR_CODES.OUTPUT_EXPIRED,
        message: 'Converted output has expired and was deleted after 24 hours.',
      });
    }
    if (job.status !== 'completed' || !job.outputFileId) {
      throw new ConflictException({
        code: ERROR_CODES.JOB_STATE_CONFLICT,
        message: `Job is currently "${job.status}" and output is not available for download.`,
      });
    }

    const outputAsset = await this.fileAssetRepo.findById(job.outputFileId);
    if (
      !outputAsset ||
      outputAsset.storageStatus !== 'active' ||
      outputAsset.expiresAt.getTime() <= Date.now()
    ) {
      throw new GoneException({
        code: ERROR_CODES.OUTPUT_EXPIRED,
        message: 'Converted output file has expired.',
      });
    }

    const ttlSeconds = this.configService.get('SIGNED_DOWNLOAD_TTL_SECONDS', { infer: true });
    const exp = Math.floor(Date.now() / 1000) + ttlSeconds;
    const encKey = this.configService.get('JOB_PAYLOAD_ENCRYPTION_KEY', { infer: true });
    const sig = createHmac('sha256', encKey)
      .update(`output:${job.id}:${exp}`)
      .digest('hex');
    const path = `/output-files/${job.id}?exp=${exp}&sig=${sig}`;

    const fallbackUrl =
      this.storageProvider.getSignedCdnUrl?.({
        publicId: outputAsset.cloudinaryPublicId,
        ttlSeconds,
        attachment: true,
      }) ??
      this.storageProvider.getSignedDownloadUrl({
        publicId: outputAsset.cloudinaryPublicId,
        ttlSeconds,
        attachment: true,
      });

    const downloadUrl = publicApiBaseUrl
      ? `${publicApiBaseUrl.replace(/\/+$/, '')}${path}`
      : fallbackUrl;

    return {
      downloadUrl,
      path,
      outputFilename: job.outputFilename ?? outputAsset.sanitizedFilename,
      mimeType: outputAsset.mimeType,
      sizeBytes: outputAsset.sizeBytes,
      expiresAt: new Date(exp * 1000).toISOString(),
    };
  }

  async getSignedOutputDownloadPayload(
    jobId: string,
    expRaw: string,
    sigRaw: string,
  ): Promise<
    | { kind: 'buffer'; buffer: Buffer; filename: string; mimeType: string }
    | {
        kind: 'stream';
        stream: NodeJS.ReadableStream;
        contentLength?: number;
        filename: string;
        mimeType: string;
      }
  > {
    const expSec = Number(expRaw);
    if (!Number.isFinite(expSec) || expSec < Math.floor(Date.now() / 1000)) {
      throw new ForbiddenException({
        code: ERROR_CODES.TIMESTAMP_EXPIRED,
        message: 'Download URL has expired.',
      });
    }

    const encKey = this.configService.get('JOB_PAYLOAD_ENCRYPTION_KEY', { infer: true });
    const expectedHex = createHmac('sha256', encKey)
      .update(`output:${jobId}:${expRaw}`)
      .digest('hex');

    const gotBuf = Buffer.from(sigRaw, 'utf8');
    const expBuf = Buffer.from(expectedHex, 'utf8');
    if (gotBuf.length !== expBuf.length || !timingSafeEqual(gotBuf, expBuf)) {
      throw new ForbiddenException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Invalid download URL signature.',
      });
    }

    const job = await this.jobRepo.findById(jobId);
    if (!job || job.status === 'expired' || job.status !== 'completed' || !job.outputFileId) {
      throw new GoneException({
        code: ERROR_CODES.OUTPUT_EXPIRED,
        message: 'Converted output is unavailable or has expired.',
      });
    }

    const outputAsset = await this.fileAssetRepo.findById(job.outputFileId);
    if (
      !outputAsset ||
      outputAsset.storageStatus !== 'active' ||
      outputAsset.expiresAt.getTime() <= Date.now()
    ) {
      throw new GoneException({
        code: ERROR_CODES.OUTPUT_EXPIRED,
        message: 'Converted output file has expired.',
      });
    }

    const filename = job.outputFilename ?? outputAsset.sanitizedFilename;
    const mimeType = outputAsset.mimeType;

    if (this.queueProducer.getOutputFileBytes) {
      const hotBytes = await this.queueProducer.getOutputFileBytes(job.id);
      if (hotBytes && hotBytes.byteLength > 0) {
        return { kind: 'buffer', buffer: hotBytes, filename, mimeType };
      }
    }

    const candidateUrls: string[] = [];
    const cdnUrl = this.storageProvider.getSignedCdnUrl?.({
      publicId: outputAsset.cloudinaryPublicId,
      ttlSeconds: 300,
      attachment: false,
    });
    if (cdnUrl) {
      candidateUrls.push(cdnUrl);
    }
    candidateUrls.push(
      this.storageProvider.getSignedDownloadUrl({
        publicId: outputAsset.cloudinaryPublicId,
        ttlSeconds: 300,
        attachment: false,
      }),
    );

    let upstreamRes: Response | null = null;
    for (const url of candidateUrls) {
      try {
        const res = await fetch(url, { redirect: 'follow' });
        if (res.ok && res.body) {
          upstreamRes = res;
          break;
        }
      } catch {
        // Try next candidate URL
      }
    }

    if (!upstreamRes || !upstreamRes.body) {
      throw new ServiceUnavailableException({
        code: ERROR_CODES.STORAGE_ERROR,
        message: 'Unable to fetch converted file from storage.',
      });
    }

    const rawLength = Number(upstreamRes.headers.get('content-length') ?? outputAsset.sizeBytes);
    const contentLength =
      Number.isFinite(rawLength) && rawLength > 0 ? rawLength : outputAsset.sizeBytes;
    const sourceStream = Readable.fromWeb(upstreamRes.body as never);
    const maxCacheBytes = 12 * 1024 * 1024;

    if (
      this.queueProducer.setOutputFileBytes &&
      contentLength > 0 &&
      contentLength <= maxCacheBytes
    ) {
      const tee = new PassThrough();
      const chunks: Buffer[] = [];
      let totalCaptured = 0;
      let abortedCapture = false;

      sourceStream.on('data', (chunk: Buffer) => {
        if (!abortedCapture) {
          totalCaptured += chunk.byteLength;
          if (totalCaptured <= maxCacheBytes) {
            chunks.push(Buffer.from(chunk));
          } else {
            abortedCapture = true;
            chunks.length = 0;
          }
        }
      });
      sourceStream.on('end', () => {
        if (!abortedCapture && chunks.length > 0) {
          void this.queueProducer
            .setOutputFileBytes?.(job.id, Buffer.concat(chunks), 1800)
            .catch(() => undefined);
        }
      });
      sourceStream.on('error', (err) => tee.destroy(err));
      sourceStream.pipe(tee);

      return { kind: 'stream', stream: tee, contentLength, filename, mimeType };
    }

    return { kind: 'stream', stream: sourceStream, contentLength, filename, mimeType };
  }

  async getPreviewInfo(
    deviceId: string,
    jobId: string,
    password?: string,
    uptoRaw?: number,
    fromRaw?: number,
    toRaw?: number,
  ) {
    const job = await this.requireOwnedJob(deviceId, jobId);
    if (job.status === 'expired') {
      throw new GoneException({
        code: ERROR_CODES.OUTPUT_EXPIRED,
        message: 'Converted output has expired and was deleted after 24 hours.',
      });
    }
    if (job.status !== 'completed' || !job.outputFileId) {
      throw new ConflictException({
        code: ERROR_CODES.JOB_STATE_CONFLICT,
        message: `Job is currently "${job.status}" and output is not available for preview.`,
      });
    }

    const outputAsset = await this.fileAssetRepo.findById(job.outputFileId);
    if (
      !outputAsset ||
      outputAsset.storageStatus !== 'active' ||
      outputAsset.expiresAt.getTime() <= Date.now()
    ) {
      throw new GoneException({
        code: ERROR_CODES.OUTPUT_EXPIRED,
        message: 'Converted output file has expired.',
      });
    }

    const outputFilename = job.outputFilename ?? outputAsset.sanitizedFilename;
    const ext = (extname(outputFilename) || outputAsset.extension || '.pdf').toLowerCase();
    const ttlSeconds = this.configService.get('SIGNED_DOWNLOAD_TTL_SECONDS', { infer: true });
    const expiresAt = new Date(Date.now() + ttlSeconds * 1000).toISOString();
    const fromPage = Math.max(1, Math.min(200, Number.isFinite(fromRaw) ? Number(fromRaw) : 1));
    const fallbackTo = Number.isFinite(uptoRaw) ? Number(uptoRaw) : 10;
    const toPage = Math.max(
      fromPage,
      Math.min(200, Number.isFinite(toRaw) ? Number(toRaw) : fallbackTo),
    );
    const encKey = this.configService.get('JOB_PAYLOAD_ENCRYPTION_KEY', { infer: true });

    if (ext === '.png' || ext === '.jpg' || ext === '.jpeg' || ext === '.webp') {
      const inlineUrl = this.storageProvider.getSignedDownloadUrl({
        publicId: outputAsset.cloudinaryPublicId,
        ttlSeconds,
        attachment: false,
      });
      return {
        jobId: job.id,
        outputFilename,
        extension: ext,
        mimeType: outputAsset.mimeType,
        sizeBytes: outputAsset.sizeBytes,
        kind: 'image' as const,
        pageCount: 1,
        totalPages: 1,
        hasMore: false,
        truncated: false,
        pages: [{ pageNumber: 1, url: inlineUrl, width: null, height: null }],
        expiresAt,
      };
    }

    const signPageUrl = (pageNumber: number, publicId?: string): { path?: string; url: string } => {
      if (publicId) {
        return {
          url: this.storageProvider.getSignedDownloadUrl({
            publicId,
            ttlSeconds,
            attachment: false,
          }),
        };
      }
      const exp = Math.floor(Date.now() / 1000) + ttlSeconds;
      const sig = createHmac('sha256', encKey)
        .update(`${job.id}:${pageNumber}:${exp}`)
        .digest('hex');
      const path = `/preview-pages/${job.id}/${pageNumber}?exp=${exp}&sig=${sig}`;
      return { path, url: path };
    };

    const signPages = (manifest: PreviewManifestRecord) => ({
      jobId: job.id,
      outputFilename,
      extension: ext,
      mimeType: outputAsset.mimeType,
      sizeBytes: outputAsset.sizeBytes,
      kind: 'pages' as const,
      pageCount: manifest.pageCount,
      totalPages: manifest.totalPages,
      hasMore: Boolean(manifest.hasMore),
      truncated: manifest.truncated,
      pages: manifest.pages.map((p) => {
        const signed = signPageUrl(p.pageNumber, p.publicId);
        return {
          pageNumber: p.pageNumber,
          ...(signed.path ? { path: signed.path } : {}),
          url: signed.url,
          width: p.width,
          height: p.height,
        };
      }),
      expiresAt,
    });

    const trimmedPassword = password?.trim() ? password : undefined;
    if (!trimmedPassword && this.queueProducer.getCachedPreviewManifest) {
      const cached = await this.queueProducer.getCachedPreviewManifest(job.id);
      if (cached && cached.pages.length > 0) {
        const targetEnd = Math.min(toPage, cached.totalPages || toPage);
        const pageNums = new Set(cached.pages.map((p) => p.pageNumber));
        let allPresent = true;
        for (let p = fromPage; p <= targetEnd; p += 1) {
          if (!pageNums.has(p)) {
            allPresent = false;
            break;
          }
        }
        if (allPresent || !cached.hasMore) {
          return signPages(cached);
        }
      }
    }

    if (!this.queueProducer.renderPreviewAndWait) {
      throw new ServiceUnavailableException({
        code: ERROR_CODES.QUEUE_UNAVAILABLE,
        message: 'Document preview worker is unavailable.',
      });
    }

    const officeExts = new Set(['.docx', '.doc', '.pptx', '.ppt', '.xlsx', '.xls', '.csv']);
    const targetQueue: WorkerQueueName = officeExts.has(ext) ? 'convert-office' : 'convert-fast';

    const signedSourceUrl = this.storageProvider.getSignedDownloadUrl({
      publicId: outputAsset.cloudinaryPublicId,
      ttlSeconds: 300,
      attachment: false,
    });

    const reply = await this.queueProducer.renderPreviewAndWait(
      {
        queue: targetQueue,
        jobId: job.id,
        deviceId,
        extension: ext,
        signedUrl: signedSourceUrl,
        fromPage,
        toPage,
        uptoPages: toPage,
        ...(trimmedPassword ? { encryptedPassword: encryptAesGcm(trimmedPassword, encKey) } : {}),
      },
      42,
    );

    if (!reply.ok) {
      if (reply.errorCode === 'PASSWORD_REQUIRED' || reply.errorCode === 'INVALID_PASSWORD') {
        throw new UnprocessableEntityException({
          code: reply.errorCode,
          message: reply.message,
        });
      }
      if (reply.errorCode === 'UNSUPPORTED_FORMAT') {
        throw new BadRequestException({
          code: ERROR_CODES.UNSUPPORTED_FORMAT,
          message: reply.message,
        });
      }
      throw new ServiceUnavailableException({
        code: reply.errorCode || ERROR_CODES.INTERNAL_ERROR,
        message: reply.message || 'Unable to generate document preview.',
      });
    }

    return signPages(reply.manifest);
  }

  async getSignedPreviewPageBuffer(
    jobId: string,
    pageNumber: number,
    expRaw: string,
    sigRaw: string,
  ): Promise<Buffer> {
    const expSec = Number(expRaw);
    if (!Number.isFinite(expSec) || expSec < Math.floor(Date.now() / 1000)) {
      throw new ForbiddenException({
        code: ERROR_CODES.TIMESTAMP_EXPIRED,
        message: 'Preview page URL has expired.',
      });
    }

    const encKey = this.configService.get('JOB_PAYLOAD_ENCRYPTION_KEY', { infer: true });
    const expectedHex = createHmac('sha256', encKey)
      .update(`${jobId}:${pageNumber}:${expRaw}`)
      .digest('hex');

    const gotBuf = Buffer.from(sigRaw, 'utf8');
    const expBuf = Buffer.from(expectedHex, 'utf8');
    if (gotBuf.length !== expBuf.length || !timingSafeEqual(gotBuf, expBuf)) {
      throw new ForbiddenException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Invalid preview page signature.',
      });
    }

    if (!this.queueProducer.getPreviewPageBytes) {
      throw new NotFoundException({
        code: ERROR_CODES.JOB_NOT_FOUND,
        message: 'Preview cache is unavailable.',
      });
    }
    const bytes = await this.queueProducer.getPreviewPageBytes(jobId, pageNumber);
    if (!bytes) {
      throw new NotFoundException({
        code: ERROR_CODES.OUTPUT_EXPIRED,
        message: 'Preview page expired or not found.',
      });
    }
    return bytes;
  }

  async cancelJob(deviceId: string, jobId: string) {
    const job = await this.requireOwnedJob(deviceId, jobId);
    if (job.status !== 'queued' && job.status !== 'processing') {
      throw new ConflictException({
        code: ERROR_CODES.JOB_STATE_CONFLICT,
        message: `Cannot cancel job in "${job.status}" state.`,
      });
    }

    const tool = this.toolsService.getToolById(job.toolId);
    if (job.status === 'queued') {
      const removed = await this.queueProducer.removeQueuedJob(tool.queue, jobId);
      if (removed) {
        await this.jobRepo.markCancelled(jobId, new Date());
        await this.jobRepo.appendStageEvent(jobId, 'cancelled', 'Job cancelled before execution.');
        return { jobId, status: 'cancelled' as const };
      }
    }

    await this.queueProducer.markCancellationFlag(jobId, 300);
    return { jobId, status: 'cancelling' as const };
  }

  async retryJob(deviceId: string, jobId: string) {
    const job = await this.requireOwnedJob(deviceId, jobId);
    if (job.status !== 'failed') {
      throw new ConflictException({
        code: ERROR_CODES.JOB_STATE_CONFLICT,
        message: `Only failed jobs can be retried (current status: "${job.status}").`,
      });
    }
    if (job.toolId === 'protect-pdf') {
      throw new BadRequestException({
        code: ERROR_CODES.RETRY_NOT_ALLOWED,
        message: 'Protect PDF passwords are never stored; please submit a new job with the password.',
      });
    }

    const tool = this.toolsService.getToolById(job.toolId);
    const assets = await this.loadAndVerifyOwnedInputs(
      deviceId,
      job.inputFileIds,
      tool.acceptedExtensions,
    );

    const updated = await this.jobRepo.resetForRetry(jobId, new Date());
    await this.jobRepo.appendStageEvent(jobId, 'queued', 'Job re-queued for retry.');

    await this.queueProducer.enqueueConversion({
      queue: tool.queue,
      jobId,
      deviceId,
      toolId: tool.id,
      inputs: assets.map((a) => ({
        fileId: a.id,
        filename: a.sanitizedFilename,
        extension: a.extension,
        signedUrl: this.storageProvider.getSignedDownloadUrl({
          publicId: a.cloudinaryPublicId,
          ttlSeconds: 600,
          attachment: false,
        }),
      })),
      options: job.sanitizedOptions,
      encryptedSecrets: {},
    });

    return this.toQueuedSummary(updated);
  }

  async deleteJob(deviceId: string, jobId: string) {
    const job = await this.requireOwnedJob(deviceId, jobId);
    const publicIdsToDelete: string[] = [];
    const assetIdsToMarkDeleted: string[] = [];

    if (job.outputFileId) {
      const outAsset = await this.fileAssetRepo.findById(job.outputFileId);
      if (outAsset && outAsset.storageStatus === 'active') {
        publicIdsToDelete.push(outAsset.cloudinaryPublicId);
        assetIdsToMarkDeleted.push(outAsset.id);
      }
    }

    for (const inputId of job.inputFileIds) {
      const refCount = await this.jobRepo.countActiveReferencesToFile(inputId, job.id);
      if (refCount === 0) {
        const inAsset = await this.fileAssetRepo.findById(inputId);
        if (inAsset && inAsset.storageStatus === 'active') {
          publicIdsToDelete.push(inAsset.cloudinaryPublicId);
          assetIdsToMarkDeleted.push(inAsset.id);
        }
      }
    }

    const previewPublicIds = this.queueProducer.deletePreviewManifest
      ? await this.queueProducer.deletePreviewManifest(job.id)
      : [];
    if (this.queueProducer.deleteOutputFileCache) {
      await this.queueProducer.deleteOutputFileCache(job.id);
    }
    for (const pid of previewPublicIds) {
      publicIdsToDelete.push(pid);
    }

    if (publicIdsToDelete.length > 0) {
      await this.storageProvider.deleteAssets(publicIdsToDelete);
      await this.fileAssetRepo.updateStorageStatus(assetIdsToMarkDeleted, 'deleted', new Date());
    }

    await this.jobRepo.deleteJob(job.id);
    return { jobId: job.id, deleted: true };
  }

  async requireOwnedJob(deviceId: string, jobId: string): Promise<ConversionJobRecord> {
    const job = await this.jobRepo.findById(jobId);
    if (!job) {
      throw new NotFoundException({
        code: ERROR_CODES.JOB_NOT_FOUND,
        message: `Job "${jobId}" does not exist.`,
      });
    }
    if (job.deviceId !== deviceId) {
      throw new ForbiddenException({
        code: ERROR_CODES.JOB_FORBIDDEN,
        message: 'You do not have permission to access this job.',
      });
    }
    return job;
  }

  private async loadAndVerifyOwnedInputs(
    deviceId: string,
    fileIds: string[],
    acceptedExtensions: string[],
  ): Promise<FileAssetRecord[]> {
    const nowMs = Date.now();
    const fetched = await Promise.all(fileIds.map((fileId) => this.fileAssetRepo.findById(fileId)));
    const assets: FileAssetRecord[] = [];

    for (let i = 0; i < fileIds.length; i += 1) {
      const fileId = fileIds[i]!;
      const asset = fetched[i];
      if (!asset) {
        throw new NotFoundException({
          code: ERROR_CODES.VALIDATION_ERROR,
          message: `Input file "${fileId}" was not found.`,
        });
      }
      if (asset.deviceId !== deviceId) {
        throw new ForbiddenException({
          code: ERROR_CODES.JOB_FORBIDDEN,
          message: `Input file "${fileId}" belongs to another device.`,
        });
      }
      if (asset.role !== 'input') {
        throw new BadRequestException({
          code: ERROR_CODES.VALIDATION_ERROR,
          message: `Asset "${fileId}" is not an input file.`,
        });
      }
      if (asset.storageStatus !== 'active' || asset.expiresAt.getTime() <= nowMs) {
        throw new GoneException({
          code: ERROR_CODES.INPUT_EXPIRED,
          message: `Input file "${fileId}" has expired. Please re-upload.`,
        });
      }
      if (!acceptedExtensions.includes(asset.extension.toLowerCase())) {
        throw new BadRequestException({
          code: ERROR_CODES.UNSUPPORTED_FORMAT,
          message: `Input file "${asset.sanitizedFilename}" (${asset.extension}) is incompatible with this tool.`,
        });
      }
      assets.push(asset);
    }

    return assets;
  }

  private toQueuedSummary(job: ConversionJobRecord) {
    return {
      jobId: job.id,
      toolId: job.toolId,
      status: job.status,
      currentStage: job.currentStage,
      queuedAt: job.queuedAt.toISOString(),
    };
  }

  private toDetailView(job: ConversionJobRecord) {
    const isExpired = job.status === 'expired' || job.expiresAt.getTime() <= Date.now();
    const liveProgress =
      job.status === 'completed'
        ? 100
        : job.status === 'queued' || job.status === 'processing'
          ? (getLiveJobProgress(job.id) ?? null)
          : null;
    return {
      jobId: job.id,
      toolId: job.toolId,
      status: job.status,
      currentStage: job.currentStage,
      progress: liveProgress,
      originalFilename: job.originalFilename,
      inputSizeBytes: job.inputSizeBytes,
      outputFilename: job.outputFilename,
      outputSizeBytes: job.outputSizeBytes,
      errorCode: job.errorCode,
      errorMessage: job.errorMessage,
      retryCount: job.retryCount,
      processingDurationMs: job.processingDurationMs,
      createdAt: job.createdAt.toISOString(),
      completedAt: job.completedAt ? job.completedAt.toISOString() : null,
      expiresAt: job.expiresAt.toISOString(),
      isExpired,
    };
  }
}
