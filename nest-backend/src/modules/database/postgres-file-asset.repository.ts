import { Injectable } from '@nestjs/common';
import type {
  AssetRole,
  FileAssetRecord,
  FileAssetRepository,
  StorageStatus,
} from '../uploads/file-asset.repository.js';
import { DatabaseService } from './database.service.js';

interface FileAssetRow {
  id: string;
  device_id: string;
  role: AssetRole;
  original_filename: string;
  sanitized_filename: string;
  extension: string;
  mime_type: string;
  size_bytes: string | number;
  page_count: number | null;
  sha256_checksum: string;
  cloudinary_public_id: string;
  cloudinary_resource_type: 'raw';
  cloudinary_delivery_type: 'authenticated';
  storage_status: StorageStatus;
  expires_at: Date;
  deleted_at: Date | null;
  created_at: Date;
}

@Injectable()
export class PostgresFileAssetRepository implements FileAssetRepository {
  constructor(private readonly db: DatabaseService) {}

  async create(record: FileAssetRecord): Promise<FileAssetRecord> {
    const res = await this.db.query<FileAssetRow>(
      `INSERT INTO file_assets (
         id, device_id, role, original_filename, sanitized_filename, extension, mime_type,
         size_bytes, page_count, sha256_checksum, cloudinary_public_id,
         cloudinary_resource_type, cloudinary_delivery_type, storage_status,
         expires_at, deleted_at, created_at
       )
       VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17)
       RETURNING *`,
      [
        record.id,
        record.deviceId,
        record.role,
        record.originalFilename,
        record.sanitizedFilename,
        record.extension,
        record.mimeType,
        record.sizeBytes,
        record.pageCount,
        record.sha256Checksum,
        record.cloudinaryPublicId,
        record.cloudinaryResourceType,
        record.cloudinaryDeliveryType,
        record.storageStatus,
        record.expiresAt,
        record.deletedAt,
        record.createdAt,
      ],
    );
    return this.mapRow(res.rows[0]);
  }

  async findById(fileId: string): Promise<FileAssetRecord | null> {
    const res = await this.db.query<FileAssetRow>(`SELECT * FROM file_assets WHERE id = $1`, [
      fileId,
    ]);
    return res.rows[0] ? this.mapRow(res.rows[0]) : null;
  }

  async findExpiredActive(now: Date, limit: number): Promise<FileAssetRecord[]> {
    const res = await this.db.query<FileAssetRow>(
      `SELECT * FROM file_assets
       WHERE storage_status IN ('active', 'failed_delete')
         AND expires_at <= $1
       ORDER BY expires_at ASC
       LIMIT $2`,
      [now, limit],
    );
    return res.rows.map((row) => this.mapRow(row));
  }

  async updateStorageStatus(
    fileIds: string[],
    status: StorageStatus,
    deletedAt: Date | null = null,
  ): Promise<void> {
    if (fileIds.length === 0) return;
    await this.db.query(
      `UPDATE file_assets
       SET storage_status = $2,
           deleted_at = COALESCE($3, deleted_at)
       WHERE id = ANY($1::uuid[])`,
      [fileIds, status, deletedAt],
    );
  }

  async expireCompletedJobsForOutputFiles(fileIds: string[]): Promise<number> {
    if (fileIds.length === 0) return 0;
    const res = await this.db.query(
      `UPDATE conversion_jobs
       SET status = 'expired'
       WHERE output_file_id = ANY($1::uuid[])
         AND status = 'completed'`,
      [fileIds],
    );
    return res.rowCount ?? 0;
  }

  private mapRow(row: FileAssetRow): FileAssetRecord {
    return {
      id: row.id,
      deviceId: row.device_id,
      role: row.role,
      originalFilename: row.original_filename,
      sanitizedFilename: row.sanitized_filename,
      extension: row.extension,
      mimeType: row.mime_type,
      sizeBytes: Number(row.size_bytes),
      pageCount: row.page_count,
      sha256Checksum: row.sha256_checksum,
      cloudinaryPublicId: row.cloudinary_public_id,
      cloudinaryResourceType: row.cloudinary_resource_type,
      cloudinaryDeliveryType: row.cloudinary_delivery_type,
      storageStatus: row.storage_status,
      expiresAt: new Date(row.expires_at),
      deletedAt: row.deleted_at ? new Date(row.deleted_at) : null,
      createdAt: new Date(row.created_at),
    };
  }
}
