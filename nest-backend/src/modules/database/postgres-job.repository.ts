import { Injectable } from '@nestjs/common';
import type {
  ConversionJobRecord,
  JobRepository,
  JobStage,
  JobStatus,
  ListJobsFilter,
} from '../jobs/job.repository.js';
import { DatabaseService } from './database.service.js';

interface JoinedJobRow {
  id: string;
  device_id: string;
  tool_id: string;
  status: JobStatus;
  current_stage: JobStage;
  sanitized_options: Record<string, unknown>;
  output_file_id: string | null;
  output_filename: string | null;
  output_size_bytes: string | number | null;
  error_code: string | null;
  error_message: string | null;
  retry_count: number;
  processing_duration_ms: string | number | null;
  queued_at: Date;
  started_at: Date | null;
  completed_at: Date | null;
  expires_at: Date;
  created_at: Date;
  input_file_ids: string[] | null;
  first_input_filename: string | null;
  total_input_bytes: string | number | null;
}

@Injectable()
export class PostgresJobRepository implements JobRepository {
  constructor(private readonly db: DatabaseService) {}

  async create(record: ConversionJobRecord): Promise<ConversionJobRecord> {
    if (record.inputFileIds.length === 0) {
      await this.db.query(
        `INSERT INTO conversion_jobs (
           id, device_id, tool_id, status, current_stage, sanitized_options,
           output_file_id, output_filename, error_code, error_message,
           retry_count, processing_duration_ms, queued_at, started_at, completed_at,
           expires_at, created_at
         )
         VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)`,
        [
          record.id,
          record.deviceId,
          record.toolId,
          record.status,
          record.currentStage,
          JSON.stringify(record.sanitizedOptions),
          record.outputFileId,
          record.outputFilename,
          record.errorCode,
          record.errorMessage,
          record.retryCount,
          record.processingDurationMs,
          record.queuedAt,
          record.startedAt,
          record.completedAt,
          record.expiresAt,
          record.createdAt,
        ],
      );
    } else {
      await this.db.query(
        `WITH job_ins AS (
           INSERT INTO conversion_jobs (
             id, device_id, tool_id, status, current_stage, sanitized_options,
             output_file_id, output_filename, error_code, error_message,
             retry_count, processing_duration_ms, queued_at, started_at, completed_at,
             expires_at, created_at
           )
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)
           RETURNING id
         )
         INSERT INTO job_input_files (job_id, file_id, sort_order)
         SELECT job_ins.id, inp.fid, inp.ord - 1
         FROM job_ins
         CROSS JOIN UNNEST($18::uuid[]) WITH ORDINALITY AS inp(fid, ord)`,
        [
          record.id,
          record.deviceId,
          record.toolId,
          record.status,
          record.currentStage,
          JSON.stringify(record.sanitizedOptions),
          record.outputFileId,
          record.outputFilename,
          record.errorCode,
          record.errorMessage,
          record.retryCount,
          record.processingDurationMs,
          record.queuedAt,
          record.startedAt,
          record.completedAt,
          record.expiresAt,
          record.createdAt,
          record.inputFileIds,
        ],
      );
    }

    return { ...record, inputFileIds: [...record.inputFileIds] };
  }

  async findById(jobId: string): Promise<ConversionJobRecord | null> {
    const res = await this.db.query<JoinedJobRow>(
      `SELECT cj.*,
              out_f.size_bytes AS output_size_bytes,
              COALESCE(
                ARRAY_AGG(jif.file_id ORDER BY jif.sort_order) FILTER (WHERE jif.file_id IS NOT NULL),
                '{}'
              ) AS input_file_ids,
              (SELECT fa.sanitized_filename
               FROM job_input_files j2
               JOIN file_assets fa ON fa.id = j2.file_id
               WHERE j2.job_id = cj.id
               ORDER BY j2.sort_order ASC
               LIMIT 1) AS first_input_filename,
              (SELECT COALESCE(SUM(fa.size_bytes), 0)
               FROM job_input_files j3
               JOIN file_assets fa ON fa.id = j3.file_id
               WHERE j3.job_id = cj.id) AS total_input_bytes
       FROM conversion_jobs cj
       LEFT JOIN file_assets out_f ON out_f.id = cj.output_file_id
       LEFT JOIN job_input_files jif ON jif.job_id = cj.id
       WHERE cj.id = $1
       GROUP BY cj.id, out_f.size_bytes`,
      [jobId],
    );
    return res.rows[0] ? this.mapRow(res.rows[0]) : null;
  }

  async listByDevice(filter: ListJobsFilter): Promise<ConversionJobRecord[]> {
    const params: unknown[] = [filter.deviceId];
    const conditions = ['cj.device_id = $1'];

    if (filter.status) {
      params.push(filter.status);
      conditions.push(`cj.status = $${params.length}`);
    }
    if (filter.cursor) {
      params.push(filter.cursor);
      conditions.push(`cj.created_at < $${params.length}`);
    }
    params.push(filter.limit);

    const res = await this.db.query<JoinedJobRow>(
      `SELECT cj.*,
              out_f.size_bytes AS output_size_bytes,
              COALESCE(
                ARRAY_AGG(jif.file_id ORDER BY jif.sort_order) FILTER (WHERE jif.file_id IS NOT NULL),
                '{}'
              ) AS input_file_ids,
              (SELECT fa.sanitized_filename
               FROM job_input_files j2
               JOIN file_assets fa ON fa.id = j2.file_id
               WHERE j2.job_id = cj.id
               ORDER BY j2.sort_order ASC
               LIMIT 1) AS first_input_filename,
              (SELECT COALESCE(SUM(fa.size_bytes), 0)
               FROM job_input_files j3
               JOIN file_assets fa ON fa.id = j3.file_id
               WHERE j3.job_id = cj.id) AS total_input_bytes
       FROM conversion_jobs cj
       LEFT JOIN file_assets out_f ON out_f.id = cj.output_file_id
       LEFT JOIN job_input_files jif ON jif.job_id = cj.id
       WHERE ${conditions.join(' AND ')}
       GROUP BY cj.id, out_f.size_bytes
       ORDER BY cj.created_at DESC
       LIMIT $${params.length}`,
      params,
    );
    return res.rows.map((row) => this.mapRow(row));
  }

  async updateStage(jobId: string, stage: JobStage, status?: JobStatus): Promise<void> {
    if (status) {
      await this.db.query(
        `UPDATE conversion_jobs
         SET current_stage = $2,
             status = $3,
             started_at = CASE WHEN $3 = 'processing' AND started_at IS NULL THEN NOW() ELSE started_at END
         WHERE id = $1`,
        [jobId, stage, status],
      );
      return;
    }

    await this.db.query(`UPDATE conversion_jobs SET current_stage = $2 WHERE id = $1`, [
      jobId,
      stage,
    ]);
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
    await this.db.query(
      `UPDATE conversion_jobs
       SET status = 'completed',
           current_stage = 'completed',
           output_file_id = $2,
           output_filename = $3,
           processing_duration_ms = $4,
           completed_at = $5,
           expires_at = $6,
           error_code = NULL,
           error_message = NULL
       WHERE id = $1`,
      [
        input.jobId,
        input.outputFileId,
        input.outputFilename,
        input.processingDurationMs,
        input.completedAt,
        input.expiresAt,
      ],
    );
  }

  async markFailed(input: {
    jobId: string;
    errorCode: string;
    errorMessage: string;
    completedAt: Date;
  }): Promise<void> {
    await this.db.query(
      `UPDATE conversion_jobs
       SET status = 'failed',
           current_stage = 'failed',
           error_code = $2,
           error_message = $3,
           completed_at = $4
       WHERE id = $1`,
      [input.jobId, input.errorCode, input.errorMessage, input.completedAt],
    );
  }

  async markCancelled(jobId: string, cancelledAt: Date): Promise<void> {
    await this.db.query(
      `UPDATE conversion_jobs
       SET status = 'cancelled',
           current_stage = 'cancelled',
           completed_at = $2
       WHERE id = $1`,
      [jobId, cancelledAt],
    );
  }

  async resetForRetry(jobId: string, queuedAt: Date): Promise<ConversionJobRecord> {
    await this.db.query(
      `UPDATE conversion_jobs
       SET status = 'queued',
           current_stage = 'queued',
           retry_count = retry_count + 1,
           error_code = NULL,
           error_message = NULL,
           started_at = NULL,
           completed_at = NULL,
           queued_at = $2
       WHERE id = $1`,
      [jobId, queuedAt],
    );
    const updated = await this.findById(jobId);
    if (!updated) {
      throw new Error(`Job ${jobId} not found after retry update`);
    }
    return updated;
  }

  async deleteJob(jobId: string): Promise<void> {
    await this.db.query(`DELETE FROM conversion_jobs WHERE id = $1`, [jobId]);
  }

  async appendStageEvent(jobId: string, stage: string, message?: string): Promise<void> {
    await this.db.query(
      `INSERT INTO job_stage_events (job_id, stage, message) VALUES ($1, $2, $3)`,
      [jobId, stage, message ?? null],
    );
  }

  async countActiveReferencesToFile(fileId: string, excludeJobId: string): Promise<number> {
    const res = await this.db.query<{ cnt: string }>(
      `SELECT COUNT(*)::text AS cnt
       FROM job_input_files
       WHERE file_id = $1 AND job_id <> $2`,
      [fileId, excludeJobId],
    );
    return Number(res.rows[0]?.cnt ?? 0);
  }

  private mapRow(row: JoinedJobRow): ConversionJobRecord {
    return {
      id: row.id,
      deviceId: row.device_id,
      toolId: row.tool_id,
      status: row.status,
      currentStage: row.current_stage,
      sanitizedOptions: row.sanitized_options ?? {},
      inputFileIds: row.input_file_ids ?? [],
      originalFilename: row.first_input_filename ?? 'document',
      inputSizeBytes: Number(row.total_input_bytes ?? 0),
      outputFileId: row.output_file_id,
      outputFilename: row.output_filename,
      outputSizeBytes: row.output_size_bytes !== null ? Number(row.output_size_bytes) : null,
      errorCode: row.error_code,
      errorMessage: row.error_message,
      retryCount: row.retry_count,
      processingDurationMs:
        row.processing_duration_ms !== null ? Number(row.processing_duration_ms) : null,
      queuedAt: new Date(row.queued_at),
      startedAt: row.started_at ? new Date(row.started_at) : null,
      completedAt: row.completed_at ? new Date(row.completed_at) : null,
      expiresAt: new Date(row.expires_at),
      createdAt: new Date(row.created_at),
    };
  }
}
