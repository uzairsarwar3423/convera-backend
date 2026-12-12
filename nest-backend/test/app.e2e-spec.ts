import { INestApplication, ValidationPipe } from '@nestjs/common';
import { Test, TestingModule } from '@nestjs/testing';
import { createHmac } from 'node:crypto';
import { io as createSocketClient } from 'socket.io-client';
import request from 'supertest';
import { App } from 'supertest/types.js';
import { sha256Hex } from '../src/common/crypto/aes-gcm.util.js';
import { JOB_QUEUE_PRODUCER, type JobQueueProducer } from '../src/modules/jobs/job-queue.port.js';
import { JobEventsSubscriber } from '../src/modules/realtime/job-events.subscriber.js';
import { STORAGE_PROVIDER, type StorageProvider } from '../src/modules/storage/storage.interface.js';
import { AppModule } from './../src/app.module.js';

describe('Convera API Phase 2–5 (e2e)', () => {
  let app: INestApplication<App>;
  let uploadPrivateRawSpy: ReturnType<typeof vi.fn>;
  let enqueueSpy: ReturnType<typeof vi.fn>;
  let storageMock: StorageProvider;
  let queueMock: JobQueueProducer;
  let subscriber: JobEventsSubscriber;

  beforeEach(async () => {
    uploadPrivateRawSpy = vi.fn(async ({ publicId, buffer }: { publicId: string; buffer: Buffer }) => ({
      publicId,
      resourceType: 'raw' as const,
      deliveryType: 'authenticated' as const,
      bytes: buffer.length,
    }));
    storageMock = {
      uploadPrivateRaw: uploadPrivateRawSpy as StorageProvider['uploadPrivateRaw'],
      getSignedDownloadUrl: ({ publicId }) => `https://signed.example/${publicId}`,
      deleteAssets: vi.fn().mockResolvedValue(undefined),
    };

    enqueueSpy = vi.fn().mockResolvedValue(undefined);
    const idemp = new Map<string, string>();
    queueMock = {
      enqueueConversion: enqueueSpy as JobQueueProducer['enqueueConversion'],
      removeQueuedJob: vi.fn().mockResolvedValue(true),
      markCancellationFlag: vi.fn().mockResolvedValue(undefined),
      getIdempotentJobId: async (d, k) => idemp.get(`${d}:${k}`) ?? null,
      setIdempotentJobId: async (d, k, j) => {
        idemp.set(`${d}:${k}`, j);
      },
      getOutputFileBytes: async () => Buffer.from('%PDF-1.7-HOT-CACHE'),
    };

    const moduleFixture: TestingModule = await Test.createTestingModule({
      imports: [AppModule],
    })
      .overrideProvider(STORAGE_PROVIDER)
      .useValue(storageMock)
      .overrideProvider(JOB_QUEUE_PRODUCER)
      .useValue(queueMock)
      .compile();

    app = moduleFixture.createNestApplication({ rawBody: true });
    app.setGlobalPrefix('api/v1');
    app.useGlobalPipes(
      new ValidationPipe({
        whitelist: true,
        forbidNonWhitelisted: true,
        transform: true,
      }),
    );
    await app.listen(0);
    subscriber = moduleFixture.get(JobEventsSubscriber);
  });

  afterEach(async () => {
    await app?.close();
  });

  function signHeaders(deviceId: string, secretHash: string, method: string, path: string, body = '') {
    const ts = String(Date.now());
    const signature = createHmac('sha256', secretHash)
      .update(`${method.toUpperCase()}\n${path}\n${ts}\n${sha256Hex(body)}`)
      .digest('hex');
    return { ts, signature };
  }

  it('/api/v1/health (GET) and /api/v1/tools (GET) return canonical envelopes', async () => {
    const health = await request(app.getHttpServer()).get('/api/v1/health').expect(200);
    expect(health.headers['x-request-id']).toMatch(/^req_/);
    expect(health.body.data.status).toBe('ok');

    const tools = await request(app.getHttpServer()).get('/api/v1/tools').expect(200);
    expect(tools.body.data.tools).toHaveLength(14);
  });

  it('executes upload -> create job -> Socket.IO live stage/completion -> signed download', async () => {
    const deviceId = '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01';
    const secretHash = sha256Hex('mobile-secret-key-abc');

    await request(app.getHttpServer())
      .post('/api/v1/devices/register')
      .send({ deviceId, secretHash, platform: 'ios', appVersion: '1.0.0' })
      .expect(201);

    // Upload valid PDF
    const upAuth = signHeaders(deviceId, secretHash, 'POST', '/api/v1/uploads');
    const upRes = await request(app.getHttpServer())
      .post('/api/v1/uploads')
      .set('X-Device-Id', deviceId)
      .set('X-Device-Timestamp', upAuth.ts)
      .set('X-Device-Signature', upAuth.signature)
      .field('toolId', 'compress-pdf')
      .attach('file', Buffer.from('%PDF-1.7\n%sample\n'), 'contract.pdf')
      .expect(201);
    const fileId = upRes.body.data.fileId as string;

    // Create conversion job
    const jobPayload = JSON.stringify({
      toolId: 'compress-pdf',
      inputFileIds: [fileId],
      options: { preset: 'balanced' },
    });
    const jobAuth = signHeaders(deviceId, secretHash, 'POST', '/api/v1/jobs', jobPayload);
    const jobRes = await request(app.getHttpServer())
      .post('/api/v1/jobs')
      .set('Content-Type', 'application/json')
      .set('X-Device-Id', deviceId)
      .set('X-Device-Timestamp', jobAuth.ts)
      .set('X-Device-Signature', jobAuth.signature)
      .send(jobPayload)
      .expect(202);

    const jobId = jobRes.body.data.jobId as string;
    expect(enqueueSpy).toHaveBeenCalledTimes(1);

    // Connect Socket.IO client to /jobs namespace with HMAC auth
    const baseUrl = await app.getUrl();
    const wsTs = String(Date.now());
    const wsSig = createHmac('sha256', secretHash)
      .update(`WS\n/jobs\n${wsTs}\n${sha256Hex('')}`)
      .digest('hex');

    const socket = createSocketClient(`${baseUrl}/jobs`, {
      transports: ['websocket'],
      auth: { deviceId, timestamp: wsTs, signature: wsSig },
    });

    const receivedStages: string[] = [];
    const completedPromise = new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Timed out waiting for job:completed')), 5000);
      socket.on('connect_error', (err) => {
        clearTimeout(timer);
        reject(err);
      });
      socket.on('job:stage', (evt: { stage: string }) => {
        receivedStages.push(evt.stage);
      });
      socket.on('job:completed', (evt: Record<string, unknown>) => {
        clearTimeout(timer);
        resolve(evt);
      });
      socket.on('connect', () => {
        socket.emit('job:subscribe', { jobId }, async () => {
          await subscriber.handleEvent({
            jobId,
            deviceId,
            stage: 'compressing',
            message: 'Compressing...',
          });
          await subscriber.handleEvent({
            jobId,
            deviceId,
            stage: 'completed',
            outputPublicId: `convera/test/${deviceId}/outputs/${jobId}/out.pdf`,
            outputFilename: 'contract_compressed.pdf',
            outputExtension: '.pdf',
            outputMimeType: 'application/pdf',
            outputSizeBytes: 512,
            outputSha256: 'abc',
            processingDurationMs: 900,
          });
        });
      });
    });

    const completedEvt = await completedPromise;
    socket.disconnect();

    expect(receivedStages).toContain('compressing');
    expect(completedEvt.outputFilename).toBe('contract_compressed.pdf');

    // Download signed URL
    const dlPath = `/api/v1/jobs/${jobId}/download`;
    const dlAuth = signHeaders(deviceId, secretHash, 'GET', dlPath);
    const dlRes = await request(app.getHttpServer())
      .get(dlPath)
      .set('X-Device-Id', deviceId)
      .set('X-Device-Timestamp', dlAuth.ts)
      .set('X-Device-Signature', dlAuth.signature)
      .expect(200);

    expect(dlRes.body.data.outputFilename).toBe('contract_compressed.pdf');
    expect(dlRes.body.data.path).toContain(`/output-files/${jobId}`);
    expect(dlRes.body.data.downloadUrl).toContain(`/api/v1/output-files/${jobId}`);

    const streamRes = await request(app.getHttpServer())
      .get(`/api/v1${dlRes.body.data.path}`)
      .expect(200);
    expect(streamRes.headers['content-disposition']).toContain('contract_compressed.pdf');
    expect(streamRes.headers['accept-ranges']).toBe('bytes');
    expect(streamRes.headers['content-length']).toBe(
      String(Buffer.byteLength('%PDF-1.7-HOT-CACHE')),
    );
    expect(Buffer.from(streamRes.body).toString('utf8')).toBe('%PDF-1.7-HOT-CACHE');
  });

  it('enforces rate limit 429 on /api/v1/devices/register', async () => {
    const deviceId = '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c02';
    const secretHash = sha256Hex('throttle-test-secret');

    for (let i = 0; i < 10; i += 1) {
      await request(app.getHttpServer())
        .post('/api/v1/devices/register')
        .send({ deviceId, secretHash, platform: 'android', appVersion: '1.0.0' })
        .expect(201);
    }

    const throttled = await request(app.getHttpServer())
      .post('/api/v1/devices/register')
      .send({ deviceId, secretHash, platform: 'android', appVersion: '1.0.0' })
      .expect(429);

    expect(throttled.headers['retry-after']).toBeDefined();
    expect(throttled.body.error.code).toBe('RATE_LIMITED');
  });
});
