import type { WorkerQueueName } from '../tools/tools.registry.js';

export interface BullMqInputAsset {
  fileId: string;
  filename: string;
  extension: string;
  signedUrl: string;
}

export interface EnqueueConversionPayload {
  queue: WorkerQueueName;
  jobId: string;
  deviceId: string;
  toolId: string;
  inputs: BullMqInputAsset[];
  options: Record<string, unknown>;
  encryptedSecrets: Record<string, string>;
}

export interface PreviewManifestPage {
  pageNumber: number;
  width: number | null;
  height: number | null;
  publicId?: string;
}

export interface PreviewManifestRecord {
  kind: 'pages';
  pageCount: number;
  totalPages: number;
  hasMore?: boolean;
  truncated: boolean;
  pages: PreviewManifestPage[];
}

export interface EnqueuePreviewPayload {
  queue: WorkerQueueName;
  jobId: string;
  deviceId: string;
  extension: string;
  signedUrl: string;
  fromPage?: number;
  toPage?: number;
  uptoPages?: number;
  encryptedPassword?: string;
}

export type PreviewRenderReply =
  | { ok: true; manifest: PreviewManifestRecord }
  | { ok: false; errorCode: string; message: string };

export const JOB_QUEUE_PRODUCER = Symbol('JOB_QUEUE_PRODUCER');

export interface JobQueueProducer {
  enqueueConversion(payload: EnqueueConversionPayload): Promise<void>;
  removeQueuedJob(queue: WorkerQueueName, jobId: string): Promise<boolean>;
  markCancellationFlag(jobId: string, ttlSeconds?: number): Promise<void>;
  getIdempotentJobId(deviceId: string, idempotencyKey: string): Promise<string | null>;
  setIdempotentJobId(
    deviceId: string,
    idempotencyKey: string,
    jobId: string,
    ttlSeconds?: number,
  ): Promise<void>;
  getCachedPreviewManifest?(jobId: string): Promise<PreviewManifestRecord | null>;
  getPreviewPageBytes?(jobId: string, pageNumber: number): Promise<Buffer | null>;
  deletePreviewManifest?(jobId: string): Promise<string[]>;
  hasCachedOutputBytes?(jobId: string): Promise<boolean>;
  getOutputFileBytes?(jobId: string): Promise<Buffer | null>;
  setOutputFileBytes?(jobId: string, bytes: Buffer, ttlSeconds?: number): Promise<void>;
  deleteOutputFileCache?(jobId: string): Promise<void>;
  renderPreviewAndWait?(
    payload: EnqueuePreviewPayload,
    timeoutSeconds?: number,
  ): Promise<PreviewRenderReply>;
}
