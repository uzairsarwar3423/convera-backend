import { ConfigService } from '@nestjs/config';
import { Test } from '@nestjs/testing';
import { InMemoryJobRepository, JOB_REPOSITORY } from '../jobs/job.repository.js';
import {
  FILE_ASSET_REPOSITORY,
  InMemoryFileAssetRepository,
} from '../uploads/file-asset.repository.js';
import { JobEventsSubscriber } from './job-events.subscriber.js';
import { JobsGateway } from './jobs.gateway.js';

describe('JobEventsSubscriber', () => {
  let subscriber: JobEventsSubscriber;
  let jobRepo: InMemoryJobRepository;
  let fileRepo: InMemoryFileAssetRepository;
  let emitSpy: ReturnType<typeof vi.fn>;

  beforeEach(async () => {
    jobRepo = new InMemoryJobRepository();
    fileRepo = new InMemoryFileAssetRepository();
    emitSpy = vi.fn();

    await jobRepo.create({
      id: 'job-1',
      deviceId: 'dev-1',
      toolId: 'compress-pdf',
      status: 'queued',
      currentStage: 'queued',
      sanitizedOptions: {},
      inputFileIds: ['f-1'],
      originalFilename: 'doc.pdf',
      inputSizeBytes: 5000,
      outputFileId: null,
      outputFilename: null,
      outputSizeBytes: null,
      errorCode: null,
      errorMessage: null,
      retryCount: 0,
      processingDurationMs: null,
      queuedAt: new Date(),
      startedAt: null,
      completedAt: null,
      expiresAt: new Date(Date.now() + 86_400_000),
      createdAt: new Date(),
    });

    const moduleRef = await Test.createTestingModule({
      providers: [
        JobEventsSubscriber,
        {
          provide: ConfigService,
          useValue: {
            get: vi.fn((key: string) => {
              if (key === 'REDIS_ENABLED') return 'false';
              if (key === 'FILE_RETENTION_HOURS') return 24;
              return undefined;
            }),
          },
        },
        { provide: JobsGateway, useValue: { emitToJob: emitSpy } },
        { provide: JOB_REPOSITORY, useValue: jobRepo },
        { provide: FILE_ASSET_REPOSITORY, useValue: fileRepo },
      ],
    }).compile();

    subscriber = moduleRef.get(JobEventsSubscriber);
  });

  it('updates job status and relays stage + completion events to Socket.IO rooms', async () => {
    await subscriber.handleEvent({
      jobId: 'job-1',
      deviceId: 'dev-1',
      stage: 'compressing',
      message: 'Compressing images...',
    });

    const mid = await jobRepo.findById('job-1');
    expect(mid?.status).toBe('processing');
    expect(mid?.currentStage).toBe('compressing');
    expect(emitSpy).toHaveBeenCalledWith(
      'job-1',
      'dev-1',
      'job:stage',
      expect.objectContaining({ stage: 'compressing' }),
    );

    await subscriber.handleEvent({
      jobId: 'job-1',
      deviceId: 'dev-1',
      stage: 'completed',
      outputPublicId: 'convera/test/dev-1/outputs/job-1/out.pdf',
      outputFilename: 'doc_compressed.pdf',
      outputExtension: '.pdf',
      outputMimeType: 'application/pdf',
      outputSizeBytes: 1200,
      outputSha256: 'abc123',
      processingDurationMs: 2450,
    });

    const done = await jobRepo.findById('job-1');
    expect(done?.status).toBe('completed');
    expect(done?.outputFilename).toBe('doc_compressed.pdf');
    expect(done?.outputFileId).toBeTruthy();

    const outAsset = await fileRepo.findById(done!.outputFileId!);
    expect(outAsset?.role).toBe('output');
    expect(outAsset?.cloudinaryDeliveryType).toBe('authenticated');

    expect(emitSpy).toHaveBeenCalledWith(
      'job-1',
      'dev-1',
      'job:completed',
      expect.objectContaining({ outputFilename: 'doc_compressed.pdf', outputSizeBytes: 1200 }),
    );
  });
});
