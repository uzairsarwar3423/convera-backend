import { INestApplication, ValidationPipe } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Test, TestingModule } from '@nestjs/testing';
import { execFileSync, spawn, type ChildProcess } from 'node:child_process';
import { createHmac } from 'node:crypto';
import { createServer, type Server as HttpServer } from 'node:http';
import { io as createSocketClient } from 'socket.io-client';
import request from 'supertest';
import { App } from 'supertest/types.js';
import { sha256Hex } from '../src/common/crypto/aes-gcm.util.js';
import type { AppEnv } from '../src/config/env.validation.js';
import { STORAGE_PROVIDER, type StorageProvider } from '../src/modules/storage/storage.interface.js';
import { AppModule } from './../src/app.module.js';

const CROSS_RUNTIME =
  process.env.TEST_CROSS_RUNTIME === 'true' && process.env.REDIS_ENABLED === 'true';

describe.skipIf(!CROSS_RUNTIME)('Cross-Runtime NestJS <-> Redis <-> Python Worker (e2e)', () => {
  let app: INestApplication<App>;
  let blobServer: HttpServer;
  let blobPort: number;
  let workerProc: ChildProcess | undefined;
  const blobStore = new Map<string, Buffer>();

  beforeAll(async () => {

    blobServer = createServer((req, res) => {
      const urlPath = req.url ?? '/';
      if (req.method === 'GET' && urlPath.startsWith('/files/')) {
        const key = decodeURIComponent(urlPath.slice('/files/'.length));
        const data = blobStore.get(key);
        if (!data) {
          res.statusCode = 404;
          res.end('Not found');
          return;
        }
        res.statusCode = 200;
        res.setHeader('Content-Type', 'application/octet-stream');
        res.end(data);
        return;
      }
      if (req.method === 'PUT' && urlPath.startsWith('/upload/')) {
        const key = decodeURIComponent(urlPath.slice('/upload/'.length));
        const chunks: Buffer[] = [];
        req.on('data', (chunk: Buffer) => chunks.push(chunk));
        req.on('end', () => {
          blobStore.set(key, Buffer.concat(chunks));
          res.statusCode = 200;
          res.end('OK');
        });
        return;
      }
      res.statusCode = 404;
      res.end();
    });

    await new Promise<void>((resolve) => {
      blobServer.listen(0, '0.0.0.0', () => {
        blobPort = (blobServer.address() as { port: number }).port;
        resolve();
      });
    });

    const storageStub: StorageProvider = {
      uploadPrivateRaw: async ({ buffer, publicId }) => {
        blobStore.set(publicId, buffer);
        return {
          publicId,
          resourceType: 'raw',
          deliveryType: 'authenticated',
          bytes: buffer.length,
        };
      },
      getSignedDownloadUrl: ({ publicId }) =>
        `http://host.docker.internal:${blobPort}/files/${encodeURIComponent(publicId)}`,
      deleteAssets: async () => undefined,
    };

    const moduleFixture: TestingModule = await Test.createTestingModule({
      imports: [AppModule],
    })
      .overrideProvider(STORAGE_PROVIDER)
      .useValue(storageStub)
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
    const activeJobKey = app
      .get<ConfigService<AppEnv, true>>(ConfigService)
      .get('JOB_PAYLOAD_ENCRYPTION_KEY', { infer: true });

    // Launch real Python BullMQ worker container on convert-fast using local HTTP blob endpoint
    const pyScript = [
      'import asyncio, httpx',
      'from pathlib import Path',
      'from bullmq import Worker',
      'from convera_engine.config import EngineConfig',
      'from convera_engine.core.events import RedisEventPublisher',
      'from convera_engine.core.worker import process_conversion_job',
      'from convera_engine.main import build_default_registry',
      'class HttpBlobStorage:',
      '    async def download_to_path(self, signed_url: str, destination: Path) -> Path:',
      '        async with httpx.AsyncClient(timeout=30.0) as client:',
      '            r = await client.get(signed_url)',
      '            r.raise_for_status()',
      '            destination.write_bytes(r.content)',
      '        return destination',
      '    async def upload_private_raw(self, source_path: Path, public_id: str) -> dict:',
      '        from urllib.parse import quote',
      `        url = f"http://host.docker.internal:${blobPort}/upload/{quote(public_id, safe='')}"`,
      '        async with httpx.AsyncClient(timeout=30.0) as client:',
      '            r = await client.put(url, content=source_path.read_bytes())',
      '            r.raise_for_status()',
      '        return {"publicId": public_id, "bytes": source_path.stat().st_size, "resourceType": "raw", "deliveryType": "authenticated"}',
      'async def main():',
      '    cfg = EngineConfig.from_env()',
      '    reg = build_default_registry()',
      '    st = HttpBlobStorage()',
      '    ev = RedisEventPublisher(cfg.redis_url)',
      '    async def proc(job, _t):',
      '        return await process_conversion_job(dict(job.data), config=cfg, registry=reg, storage=st, events=ev)',
      '    w = Worker("convert-fast", proc, {"connection": cfg.redis_url, "concurrency": 2})',
      '    print("WORKER_READY", flush=True)',
      '    await asyncio.sleep(60)',
      '    await w.close()',
      '    await ev.close()',
      'asyncio.run(main())',
    ].join('\n');

    workerProc = spawn(
      'docker',
      [
        'run',
        '--rm',
        '--name',
        'convera-e2e-worker',
        '--network',
        'infrastructure_default',
        '--add-host=host.docker.internal:host-gateway',
        '-e',
        'REDIS_URL=redis://convera-redis:6379',
        '-e',
        `JOB_PAYLOAD_ENCRYPTION_KEY=${activeJobKey}`,
        'convera-python-engine:phase8',
        'python',
        '-c',
        pyScript,
      ],
      { stdio: ['ignore', 'pipe', 'pipe'] },
    );

    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Python worker failed to start')), 20_000);
      let stderrBuf = '';
      workerProc?.stdout?.on('data', (chunk: Buffer) => {
        if (chunk.toString().includes('WORKER_READY')) {
          clearTimeout(timer);
          resolve();
        }
      });
      workerProc?.stderr?.on('data', (chunk: Buffer) => {
        stderrBuf += chunk.toString();
      });
      workerProc?.on('exit', (code) => {
        clearTimeout(timer);
        reject(new Error(`Python worker exited early (${code}): ${stderrBuf}`));
      });
    });
  }, 45_000);

  afterAll(async () => {
    try {
      execFileSync('docker', ['rm', '-f', 'convera-e2e-worker'], { stdio: 'ignore' });
    } catch {
      // ignore if already exited
    }
    workerProc?.kill();
    await app?.close();
    blobServer?.close();
  });

  it('executes real protect-pdf job across NestJS -> Redis -> Python Docker -> Socket.IO', async () => {
    const validPdf = execFileSync(
      'docker',
      [
        'run',
        '--rm',
        'convera-python-engine:phase8',
        'python',
        '-c',
        'import io, pikepdf, sys; b=io.BytesIO(); p=pikepdf.Pdf.new(); p.add_blank_page(); p.save(b); sys.stdout.buffer.write(b.getvalue())',
      ],
    );

    const deviceId = '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c77';
    const secretHash = sha256Hex('cross-runtime-secret');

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
      .field('toolId', 'protect-pdf')
      .attach('file', validPdf, 'confidential.pdf')
      .expect(201);

    const fileId = upRes.body.data.fileId as string;

    const baseUrl = await app.getUrl();
    const wsTs = String(Date.now());
    const wsSig = createHmac('sha256', secretHash)
      .update(`WS\n/jobs\n${wsTs}\n${sha256Hex('')}`)
      .digest('hex');

    const socket = createSocketClient(`${baseUrl}/jobs`, {
      transports: ['websocket'],
      auth: { deviceId, timestamp: wsTs, signature: wsSig },
    });

    await new Promise<void>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('WS connect timeout')), 5000);
      socket.on('connect', () => {
        clearTimeout(timer);
        resolve();
      });
      socket.on('connect_error', (err) => {
        clearTimeout(timer);
        reject(err);
      });
    });

    const jobBody = JSON.stringify({
      toolId: 'protect-pdf',
      inputFileIds: [fileId],
      options: { userPassword: 'CrossRuntime#2026', allowPrinting: true, allowCopying: false },
    });
    const jobTs = String(Date.now());
    const jobSig = createHmac('sha256', secretHash)
      .update(`POST\n/api/v1/jobs\n${jobTs}\n${sha256Hex(jobBody)}`)
      .digest('hex');

    const completedPromise = new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('Cross-runtime job timeout')), 20_000);
      socket.on('job:completed', (evt: Record<string, unknown>) => {
        clearTimeout(timer);
        resolve(evt);
      });
      socket.on('job:failed', (evt: Record<string, unknown>) => {
        clearTimeout(timer);
        reject(new Error(`Worker job failed: ${JSON.stringify(evt)}`));
      });
    });

    const jobRes = await request(app.getHttpServer())
      .post('/api/v1/jobs')
      .set('Content-Type', 'application/json')
      .set('X-Device-Id', deviceId)
      .set('X-Device-Timestamp', jobTs)
      .set('X-Device-Signature', jobSig)
      .send(jobBody)
      .expect(202);

    const jobId = jobRes.body.data.jobId as string;
    socket.emit('job:subscribe', { jobId });

    const completedEvt = await completedPromise;
    socket.disconnect();

    expect(completedEvt.outputFilename).toBe('confidential_protected.pdf');

    // Verify encrypted PDF bytes stored by Python worker actually unlock with CrossRuntime#2026
    const dlPath = `/api/v1/jobs/${jobId}/download`;
    const dlTs = String(Date.now());
    const dlSig = createHmac('sha256', secretHash)
      .update(`GET\n${dlPath}\n${dlTs}\n${sha256Hex('')}`)
      .digest('hex');
    const dlRes = await request(app.getHttpServer())
      .get(dlPath)
      .set('X-Device-Id', deviceId)
      .set('X-Device-Timestamp', dlTs)
      .set('X-Device-Signature', dlSig)
      .expect(200);

    const streamPath = `/api/v1${String(dlRes.body.data.path)}`;
    const fileRes = await request(app.getHttpServer()).get(streamPath).expect(200);
    const encryptedBytes = Buffer.isBuffer(fileRes.body)
      ? fileRes.body
      : Buffer.from(fileRes.text);
    expect(encryptedBytes.length).toBeGreaterThan(0);
    expect(encryptedBytes.subarray(0, 5).toString('ascii')).toBe('%PDF-');

    const unlockedPages = execFileSync(
      'docker',
      [
        'run',
        '--rm',
        '-i',
        'convera-python-engine:phase8',
        'python',
        '-c',
        'import io, pikepdf, sys; data=sys.stdin.buffer.read(); p=pikepdf.open(io.BytesIO(data), password="CrossRuntime#2026"); print(len(p.pages))',
      ],
      { input: encryptedBytes! },
    )
      .toString()
      .trim();

    expect(unlockedPages).toBe('1');
  }, 30_000);
});
