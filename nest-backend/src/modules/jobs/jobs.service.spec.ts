import { BadRequestException, ForbiddenException, GoneException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Test } from '@nestjs/testing';
import { randomBytes } from 'node:crypto';
import { STORAGE_PROVIDER, type StorageProvider } from '../storage/storage.interface.js';
import { ToolsService } from '../tools/tools.service.js';
import {
  FILE_ASSET_REPOSITORY,
  InMemoryFileAssetRepository,
  type FileAssetRecord,
} from '../uploads/file-asset.repository.js';
import { JOB_QUEUE_PRODUCER, type JobQueueProducer } from './job-queue.port.js';
import { InMemoryJobRepository, JOB_REPOSITORY } from './job.repository.js';
import { JobsService } from './jobs.service.js';

describe('JobsService', () => {
  let service: JobsService;
  let jobRepo: InMemoryJobRepository;
  let fileRepo: InMemoryFileAssetRepository;
  let enqueueSpy: ReturnType<typeof vi.fn>;
  let removeSpy: ReturnType<typeof vi.fn>;
  let cancelFlagSpy: ReturnType<typeof vi.fn>;
  let deleteAssetsSpy: ReturnType<typeof vi.fn>;
  const idempStore = new Map<string, string>();
  const encKey = randomBytes(32).toString('hex');
  const deviceA = '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01';
  const deviceB = '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c99';
  const fileA = 'f1a2b3c4-1111-4222-8333-444455556666';

  const makeInput = (id: string, deviceId: string, expiresOffsetMs = 3_600_000): FileAssetRecord => ({
    id,
    deviceId,
    role: 'input',
    originalFilename: 'doc.pdf',
    sanitizedFilename: 'doc.pdf',
    extension: '.pdf',
    mimeType: 'application/pdf',
    sizeBytes: 2048,
    pageCount: 2,
    sha256Checksum: 'deadbeef',
    cloudinaryPublicId: `convera/test/${deviceId}/inputs/${id}.pdf`,
    cloudinaryResourceType: 'raw',
    cloudinaryDeliveryType: 'authenticated',
    storageStatus: 'active',
    expiresAt: new Date(Date.now() + expiresOffsetMs),
    deletedAt: null,
    createdAt: new Date(),
  });

  beforeEach(async () => {
    idempStore.clear();
    jobRepo = new InMemoryJobRepository();
    fileRepo = new InMemoryFileAssetRepository();
    enqueueSpy = vi.fn().mockResolvedValue(undefined);
    removeSpy = vi.fn().mockResolvedValue(true);
    cancelFlagSpy = vi.fn().mockResolvedValue(undefined);
    deleteAssetsSpy = vi.fn().mockResolvedValue(undefined);

    const queueProducer: JobQueueProducer = {
      enqueueConversion: enqueueSpy as JobQueueProducer['enqueueConversion'],
      removeQueuedJob: removeSpy as JobQueueProducer['removeQueuedJob'],
      markCancellationFlag: cancelFlagSpy as JobQueueProducer['markCancellationFlag'],
      getIdempotentJobId: async (d, k) => idempStore.get(`${d}:${k}`) ?? null,
      setIdempotentJobId: async (d, k, j) => {
        idempStore.set(`${d}:${k}`, j);
      },
      getCachedPreviewManifest: async () => null,
      getPreviewPageBytes: async (_j, p) => Buffer.from(`RIFF0000WEBP_P${p}`),
      deletePreviewManifest: async () => [],
      getOutputFileBytes: async () => Buffer.from('%PDF-1.7-CACHED-OUTPUT'),
      deleteOutputFileCache: async () => undefined,
      renderPreviewAndWait: async () => ({
        ok: true,
        manifest: {
          kind: 'pages',
          pageCount: 2,
          totalPages: 2,
          hasMore: false,
          truncated: false,
          pages: [
            { pageNumber: 1, width: 800, height: 1000 },
            { pageNumber: 2, width: 800, height: 1000 },
          ],
        },
      }),
    };

    const storageProvider: StorageProvider = {
      uploadPrivateRaw: vi.fn(),
      getSignedDownloadUrl: ({ publicId }) => `https://signed.example/${publicId}`,
      deleteAssets: deleteAssetsSpy as StorageProvider['deleteAssets'],
    };

    const moduleRef = await Test.createTestingModule({
      providers: [
        JobsService,
        ToolsService,
        {
          provide: ConfigService,
          useValue: {
            get: vi.fn((key: string) => {
              if (key === 'JOB_PAYLOAD_ENCRYPTION_KEY') return encKey;
              if (key === 'FILE_RETENTION_HOURS') return 24;
              if (key === 'SIGNED_DOWNLOAD_TTL_SECONDS') return 900;
              return undefined;
            }),
          },
        },
        { provide: JOB_REPOSITORY, useValue: jobRepo },
        { provide: FILE_ASSET_REPOSITORY, useValue: fileRepo },
        { provide: STORAGE_PROVIDER, useValue: storageProvider },
        { provide: JOB_QUEUE_PRODUCER, useValue: queueProducer },
      ],
    }).compile();

    service = moduleRef.get(JobsService);
  });

  it('creates job, deduplicates via Idempotency-Key, and prevents cross-device access', async () => {
    await fileRepo.create(makeInput(fileA, deviceA));

    const first = await service.createJob(
      deviceA,
      { toolId: 'compress-pdf', inputFileIds: [fileA], options: { preset: 'balanced' } },
      'idem-123',
    );
    const second = await service.createJob(
      deviceA,
      { toolId: 'compress-pdf', inputFileIds: [fileA], options: { preset: 'balanced' } },
      'idem-123',
    );

    expect(first.jobId).toBe(second.jobId);
    expect(enqueueSpy).toHaveBeenCalledTimes(1);

    await expect(service.getJob(deviceB, first.jobId)).rejects.toThrow(ForbiddenException);
  });

  it('rejects expired inputs with 410 Gone and blocks protect-pdf retry', async () => {
    const expiredId = 'f1a2b3c4-1111-4222-8333-444455557777';
    await fileRepo.create(makeInput(expiredId, deviceA, -60_000));

    await expect(
      service.createJob(deviceA, { toolId: 'compress-pdf', inputFileIds: [expiredId] }),
    ).rejects.toThrow(GoneException);

    await fileRepo.create(makeInput(fileA, deviceA));
    const protectJob = await service.createJob(deviceA, {
      toolId: 'protect-pdf',
      inputFileIds: [fileA],
      options: { userPassword: 'SecretPassword1' },
    });
    await jobRepo.markFailed({
      jobId: protectJob.jobId,
      errorCode: 'CONVERSION_FAILED',
      errorMessage: 'boom',
      completedAt: new Date(),
    });

    await expect(service.retryJob(deviceA, protectJob.jobId)).rejects.toThrow(BadRequestException);
  });

  it('cancels queued jobs and deletes unshared assets cleanly', async () => {
    await fileRepo.create(makeInput(fileA, deviceA));
    const job = await service.createJob(deviceA, {
      toolId: 'split-pdf',
      inputFileIds: [fileA],
      options: { mode: 'all' },
    });

    const cancelRes = await service.cancelJob(deviceA, job.jobId);
    expect(cancelRes.status).toBe('cancelled');
    expect(removeSpy).toHaveBeenCalledWith('convert-fast', job.jobId);

    await service.deleteJob(deviceA, job.jobId);
    expect(deleteAssetsSpy).toHaveBeenCalledTimes(1);
    expect(await jobRepo.findById(job.jobId)).toBeNull();
  });

  it('returns direct image preview without worker and delegates document previews to worker', async () => {
    const outImgId = 'f1a2b3c4-1111-4222-8333-444455558888';
    await fileRepo.create({
      ...makeInput(outImgId, deviceA),
      role: 'output',
      originalFilename: 'slide.png',
      sanitizedFilename: 'slide.png',
      extension: '.png',
      mimeType: 'image/png',
    });
    const createdImgJob = {
      id: '11111111-2222-4333-8444-555555555551',
      deviceId: deviceA,
      toolId: 'pdf-to-image',
      status: 'completed' as const,
      currentStage: 'completed' as const,
      sanitizedOptions: {},
      inputFileIds: [],
      originalFilename: 'doc.pdf',
      inputSizeBytes: 1024,
      outputFileId: outImgId,
      outputFilename: 'slide.png',
      outputSizeBytes: 2048,
      errorCode: null,
      errorMessage: null,
      retryCount: 0,
      processingDurationMs: 100,
      queuedAt: new Date(),
      startedAt: new Date(),
      completedAt: new Date(),
      expiresAt: new Date(Date.now() + 3_600_000),
      createdAt: new Date(),
    };
    await jobRepo.create(createdImgJob);

    const preview = await service.getPreviewInfo(deviceA, createdImgJob.id);
    expect(preview.kind).toBe('image');
    expect(preview.pageCount).toBe(1);
    expect(preview.pages[0]?.url).toContain('https://signed.example/');
  });

  it('signs and streams binary document preview pages and rejects tampered signatures', async () => {
    const outPptId = 'f1a2b3c4-1111-4222-8333-444455559999';
    await fileRepo.create({
      ...makeInput(outPptId, deviceA),
      role: 'output',
      originalFilename: 'slides.pptx',
      sanitizedFilename: 'slides.pptx',
      extension: '.pptx',
      mimeType: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
    });
    const pptJob = {
      id: '22222222-3333-4333-8444-555555555552',
      deviceId: deviceA,
      toolId: 'pdf-to-ppt',
      status: 'completed' as const,
      currentStage: 'completed' as const,
      sanitizedOptions: {},
      inputFileIds: [],
      originalFilename: 'slides.pdf',
      inputSizeBytes: 1024,
      outputFileId: outPptId,
      outputFilename: 'slides.pptx',
      outputSizeBytes: 4096,
      errorCode: null,
      errorMessage: null,
      retryCount: 0,
      processingDurationMs: 200,
      queuedAt: new Date(),
      startedAt: new Date(),
      completedAt: new Date(),
      expiresAt: new Date(Date.now() + 3_600_000),
      createdAt: new Date(),
    };
    await jobRepo.create(pptJob);

    const preview = await service.getPreviewInfo(deviceA, pptJob.id);
    expect(preview.pageCount).toBe(2);
    const pageUrl = new URL(`http://localhost${preview.pages[0]!.url}`);
    const exp = pageUrl.searchParams.get('exp')!;
    const sig = pageUrl.searchParams.get('sig')!;

    const bytes = await service.getSignedPreviewPageBuffer(pptJob.id, 1, exp, sig);
    expect(bytes.toString('utf8')).toBe('RIFF0000WEBP_P1');

    await expect(
      service.getSignedPreviewPageBuffer(pptJob.id, 1, exp, 'tampered_sig'),
    ).rejects.toThrow(ForbiddenException);

    const downloadInfo = await service.getDownloadInfo(
      deviceA,
      pptJob.id,
      'https://convera.rapto.cloud/api/v1',
    );
    expect(downloadInfo.path).toContain(`/output-files/${pptJob.id}`);
    expect(downloadInfo.downloadUrl).toContain('https://convera.rapto.cloud/api/v1/output-files/');

    const dlUrl = new URL(downloadInfo.downloadUrl);
    const dlExp = dlUrl.searchParams.get('exp')!;
    const dlSig = dlUrl.searchParams.get('sig')!;
    const hotPayload = await service.getSignedOutputDownloadPayload(pptJob.id, dlExp, dlSig);
    expect(hotPayload.kind).toBe('buffer');
    if (hotPayload.kind === 'buffer') {
      expect(hotPayload.buffer.toString('utf8')).toBe('%PDF-1.7-CACHED-OUTPUT');
    }

    await expect(
      service.getSignedOutputDownloadPayload(pptJob.id, dlExp, 'tampered_sig'),
    ).rejects.toThrow(ForbiddenException);
  });
});
