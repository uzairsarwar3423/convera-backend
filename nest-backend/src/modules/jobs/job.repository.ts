export type JobStatus =
  | 'queued'
  | 'processing'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'expired';

export type JobStage =
  | 'queued'
  | 'preparing'
  | 'processing'
  | 'converting'
  | 'compressing'
  | 'finalizing'
  | 'uploading_result'
  | 'completed'
  | 'failed'
  | 'cancelled';

export interface ConversionJobRecord {
  id: string;
  deviceId: string;
  toolId: string;
  status: JobStatus;
  currentStage: JobStage;
  sanitizedOptions: Record<string, unknown>;
  inputFileIds: string[];
  originalFilename: string;
  inputSizeBytes: number;
  outputFileId: string | null;
  outputFilename: string | null;
  outputSizeBytes: number | null;
  errorCode: string | null;
  errorMessage: string | null;
  retryCount: number;
  processingDurationMs: number | null;
  queuedAt: Date;
  startedAt: Date | null;
  completedAt: Date | null;
  expiresAt: Date;
  createdAt: Date;
}

export interface ListJobsFilter {
  deviceId: string;
  limit: number;
  cursor?: Date;
  status?: JobStatus;
}

export const JOB_REPOSITORY = Symbol('JOB_REPOSITORY');

export interface JobRepository {
  create(record: ConversionJobRecord): Promise<ConversionJobRecord>;
  findById(jobId: string): Promise<ConversionJobRecord | null>;
  listByDevice(filter: ListJobsFilter): Promise<ConversionJobRecord[]>;
  updateStage(jobId: string, stage: JobStage, status?: JobStatus): Promise<void>;
  markCompleted(input: {
    jobId: string;
    outputFileId: string;
    outputFilename: string;
    outputSizeBytes: number;
    processingDurationMs: number;
    completedAt: Date;
    expiresAt: Date;
  }): Promise<void>;
  markFailed(input: {
    jobId: string;
    errorCode: string;
    errorMessage: string;
    completedAt: Date;
  }): Promise<void>;
  markCancelled(jobId: string, cancelledAt: Date): Promise<void>;
  resetForRetry(jobId: string, queuedAt: Date): Promise<ConversionJobRecord>;
  deleteJob(jobId: string): Promise<void>;
  appendStageEvent(jobId: string, stage: string, message?: string): Promise<void>;
  countActiveReferencesToFile(fileId: string, excludeJobId: string): Promise<number>;
}

/**
 * Non-production fallback store used only when DATABASE_URL is unset during unit/e2e tests.
 */
export class InMemoryJobRepository implements JobRepository {
  private readonly store = new Map<string, ConversionJobRecord>();
  private readonly stageEvents = new Map<string, Array<{ stage: string; message?: string }>>();

  async create(record: ConversionJobRecord): Promise<ConversionJobRecord> {
    this.store.set(record.id, { ...record, inputFileIds: [...record.inputFileIds] });
    return { ...record };
  }

  async findById(jobId: string): Promise<ConversionJobRecord | null> {
    const found = this.store.get(jobId);
    return found ? { ...found, inputFileIds: [...found.inputFileIds] } : null;
  }

  async listByDevice(filter: ListJobsFilter): Promise<ConversionJobRecord[]> {
    return Array.from(this.store.values())
      .filter((job) => {
        if (job.deviceId !== filter.deviceId) return false;
        if (filter.status && job.status !== filter.status) return false;
        if (filter.cursor && job.createdAt.getTime() >= filter.cursor.getTime()) return false;
        return true;
      })
      .sort((a, b) => b.createdAt.getTime() - a.createdAt.getTime())
      .slice(0, filter.limit)
      .map((j) => ({ ...j, inputFileIds: [...j.inputFileIds] }));
  }

  async updateStage(jobId: string, stage: JobStage, status?: JobStatus): Promise<void> {
    const job = this.store.get(jobId);
    if (!job) return;
    job.currentStage = stage;
    if (status) {
      job.status = status;
      if (status === 'processing' && !job.startedAt) {
        job.startedAt = new Date();
      }
    }
  }

  async markCompleted(input: {
    jobId: string;
    outputFileId: string;
    outputFilename: string;
    outputSizeBytes: number;
    processingDurationMs: number;
    completedAt: Date;
    expiresAt: Date;
  }): Promise<void> {
    const job = this.store.get(input.jobId);
    if (!job) return;
    job.status = 'completed';
    job.currentStage = 'completed';
    job.outputFileId = input.outputFileId;
    job.outputFilename = input.outputFilename;
    job.outputSizeBytes = input.outputSizeBytes;
    job.processingDurationMs = input.processingDurationMs;
    job.completedAt = input.completedAt;
    job.expiresAt = input.expiresAt;
    job.errorCode = null;
    job.errorMessage = null;
  }

  async markFailed(input: {
    jobId: string;
    errorCode: string;
    errorMessage: string;
    completedAt: Date;
  }): Promise<void> {
    const job = this.store.get(input.jobId);
    if (!job) return;
    job.status = 'failed';
    job.currentStage = 'failed';
    job.errorCode = input.errorCode;
    job.errorMessage = input.errorMessage;
    job.completedAt = input.completedAt;
  }

  async markCancelled(jobId: string, cancelledAt: Date): Promise<void> {
    const job = this.store.get(jobId);
    if (!job) return;
    job.status = 'cancelled';
    job.currentStage = 'cancelled';
    job.completedAt = cancelledAt;
  }

  async resetForRetry(jobId: string, queuedAt: Date): Promise<ConversionJobRecord> {
    const job = this.store.get(jobId);
    if (!job) {
      throw new Error(`Job ${jobId} not found`);
    }
    job.status = 'queued';
    job.currentStage = 'queued';
    job.retryCount += 1;
    job.errorCode = null;
    job.errorMessage = null;
    job.startedAt = null;
    job.completedAt = null;
    job.queuedAt = queuedAt;
    return { ...job, inputFileIds: [...job.inputFileIds] };
  }

  async deleteJob(jobId: string): Promise<void> {
    this.store.delete(jobId);
    this.stageEvents.delete(jobId);
  }

  async appendStageEvent(jobId: string, stage: string, message?: string): Promise<void> {
    const list = this.stageEvents.get(jobId) ?? [];
    list.push({ stage, message });
    this.stageEvents.set(jobId, list);
  }

  async countActiveReferencesToFile(fileId: string, excludeJobId: string): Promise<number> {
    let count = 0;
    for (const job of this.store.values()) {
      if (job.id !== excludeJobId && job.inputFileIds.includes(fileId)) {
        count += 1;
      }
    }
    return count;
  }
}
