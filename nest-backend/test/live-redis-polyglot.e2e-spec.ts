import { INestApplication, ValidationPipe } from '@nestjs/common';
import { Test, TestingModule } from '@nestjs/testing';
import { createHmac } from 'node:crypto';
import { Redis } from 'ioredis';
import { io as createSocketClient } from 'socket.io-client';
import request from 'supertest';
import { App } from 'supertest/types.js';
import { sha256Hex } from '../src/common/crypto/aes-gcm.util.js';
import { JOB_EVENTS_CHANNEL } from '../src/modules/realtime/job-events.subscriber.js';
import { STORAGE_PROVIDER, type StorageProvider } from '../src/modules/storage/storage.interface.js';
import { AppModule } from './../src/app.module.js';

const LIVE_REDIS =
  process.env.TEST_LIVE_REDIS === 'true' && process.env.REDIS_ENABLED === 'true';

describe.skipIf(!LIVE_REDIS)('Live Redis BullMQ + Pub/Sub + Socket.IO (e2e)', () => {
  let app: INestApplication<App>;

  beforeEach(async () => {

    const storageMock: StorageProvider = {
      uploadPrivateRaw: async ({ publicId, buffer }) => ({
        publicId,
        resourceType: 'raw',
        deliveryType: 'authenticated',
        bytes: buffer.length,
      }),
      getSignedDownloadUrl: ({ publicId }) => `https://signed.example/${publicId}`,
      deleteAssets: async () => undefined,
    };

    const moduleFixture: TestingModule = await Test.createTestingModule({
      imports: [AppModule],
    })
      .overrideProvider(STORAGE_PROVIDER)
      .useValue(storageMock)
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
  });

  afterEach(async () => {
    await app?.close();
  });

  it('enqueues real BullMQ job into Redis and relays Redis Pub/Sub stage events to Socket.IO', async () => {
    const deviceId = '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c55';
    const secretHash = sha256Hex('live-redis-secret');

    await request(app.getHttpServer())
      .post('/api/v1/devices/register')
      .send({ deviceId, secretHash, platform: 'ios', appVersion: '1.0.0' })
      .expect(201);

    const upTs = String(Date.now());
    const upSig = createHmac('sha256', secretHash)
      .update(`POST\n/api/v1/uploads\n${upTs}\n${sha256Hex('')}`)
      .digest('hex');

    const upRes = await request(app.getHttpServer())
      .post('/api/v1/uploads')
      .set('X-Device-Id', deviceId)
      .set('X-Device-Timestamp', upTs)
      .set('X-Device-Signature', upSig)
      .field('toolId', 'split-pdf')
      .attach('file', Buffer.from('%PDF-1.7\n%live\n'), 'live.pdf')
      .expect(201);

    const jobBody = JSON.stringify({
      toolId: 'split-pdf',
      inputFileIds: [upRes.body.data.fileId],
      options: { mode: 'all' },
    });
    const jobTs = String(Date.now());
    const jobSig = createHmac('sha256', secretHash)
      .update(`POST\n/api/v1/jobs\n${jobTs}\n${sha256Hex(jobBody)}`)
      .digest('hex');

    const jobRes = await request(app.getHttpServer())
      .post('/api/v1/jobs')
      .set('Content-Type', 'application/json')
      .set('X-Device-Id', deviceId)
      .set('X-Device-Timestamp', jobTs)
      .set('X-Device-Signature', jobSig)
      .send(jobBody)
      .expect(202);

    const jobId = jobRes.body.data.jobId as string;

    const baseUrl = await app.getUrl();
    const wsTs = String(Date.now());
    const wsSig = createHmac('sha256', secretHash)
      .update(`WS\n/jobs\n${wsTs}\n${sha256Hex('')}`)
      .digest('hex');

    const socket = createSocketClient(`${baseUrl}/jobs`, {
      transports: ['websocket'],
      auth: { deviceId, timestamp: wsTs, signature: wsSig },
    });

    const redisPub = new Redis(process.env.REDIS_URL ?? 'redis://127.0.0.1:6379');
    try {
      const completed = await new Promise<Record<string, unknown>>((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error('Live Redis WS timeout')), 7000);
        socket.on('connect_error', (err) => {
          clearTimeout(timer);
          reject(err);
        });
        socket.on('job:completed', (evt: Record<string, unknown>) => {
          clearTimeout(timer);
          resolve(evt);
        });
        socket.on('connect', () => {
          socket.emit('job:subscribe', { jobId }, async () => {
            await redisPub.publish(
              JOB_EVENTS_CHANNEL,
              JSON.stringify({
                jobId,
                deviceId,
                stage: 'completed',
                outputPublicId: `convera/test/${deviceId}/outputs/${jobId}/pages.zip`,
                outputFilename: 'live_pages.zip',
                outputExtension: '.zip',
                outputMimeType: 'application/zip',
                outputSizeBytes: 2048,
                outputSha256: 'deadbeef',
                processingDurationMs: 420,
              }),
            );
          });
        });
      });

      expect(completed.outputFilename).toBe('live_pages.zip');
    } finally {
      socket.disconnect();
      await redisPub.quit();
    }
  });
});
