export type AssetRole = 'input' | 'output';
export type StorageStatus = 'active' | 'deleting' | 'deleted' | 'failed_delete';

export interface FileAssetRecord {
  id: string;
  deviceId: string;
  role: AssetRole;
  originalFilename: string;
  sanitizedFilename: string;
  extension: string;
  mimeType: string;
  sizeBytes: number;
  pageCount: number | null;
  sha256Checksum: string;
  cloudinaryPublicId: string;
  cloudinaryResourceType: 'raw';
  cloudinaryDeliveryType: 'authenticated';
  storageStatus: StorageStatus;
  expiresAt: Date;
  deletedAt: Date | null;
  createdAt: Date;
}

export const FILE_ASSET_REPOSITORY = Symbol('FILE_ASSET_REPOSITORY');

export interface FileAssetRepository {
  create(record: FileAssetRecord): Promise<FileAssetRecord>;
  findById(fileId: string): Promise<FileAssetRecord | null>;
  findExpiredActive(now: Date, limit: number): Promise<FileAssetRecord[]>;
  updateStorageStatus(
    fileIds: string[],
    status: StorageStatus,
    deletedAt?: Date | null,
  ): Promise<void>;
  expireCompletedJobsForOutputFiles(fileIds: string[]): Promise<number>;
}

/**
 * Non-production fallback store used only when DATABASE_URL is unset during unit/e2e tests.
 */
export class InMemoryFileAssetRepository implements FileAssetRepository {
  private readonly store = new Map<string, FileAssetRecord>();

  async create(record: FileAssetRecord): Promise<FileAssetRecord> {
    this.store.set(record.id, { ...record });
    return { ...record };
  }

  async findById(fileId: string): Promise<FileAssetRecord | null> {
    const found = this.store.get(fileId);
    return found ? { ...found } : null;
  }

  async findExpiredActive(now: Date, limit: number): Promise<FileAssetRecord[]> {
    const results: FileAssetRecord[] = [];
    for (const item of this.store.values()) {
      if (
        (item.storageStatus === 'active' || item.storageStatus === 'failed_delete') &&
        item.expiresAt.getTime() <= now.getTime()
      ) {
        results.push({ ...item });
        if (results.length >= limit) break;
      }
    }
    return results;
  }

  async updateStorageStatus(
    fileIds: string[],
    status: StorageStatus,
    deletedAt: Date | null = null,
  ): Promise<void> {
    for (const id of fileIds) {
      const existing = this.store.get(id);
      if (existing) {
        existing.storageStatus = status;
        existing.deletedAt = deletedAt;
      }
    }
  }

  async expireCompletedJobsForOutputFiles(_fileIds: string[]): Promise<number> {
    return 0;
  }
}
