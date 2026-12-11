import { Inject, Injectable, Logger } from '@nestjs/common';
import { Cron } from '@nestjs/schedule';
import { STORAGE_PROVIDER, type StorageProvider } from '../storage/storage.interface.js';
import {
  FILE_ASSET_REPOSITORY,
  type FileAssetRepository,
} from '../uploads/file-asset.repository.js';

export interface CleanupRunResult {
  scanned: number;
  deleted: number;
  expiredJobs: number;
  failed: number;
}

@Injectable()
export class CleanupService {
  private readonly logger = new Logger(CleanupService.name);

  constructor(
    @Inject(FILE_ASSET_REPOSITORY)
    private readonly fileAssetRepo: FileAssetRepository,
    @Inject(STORAGE_PROVIDER)
    private readonly storageProvider: StorageProvider,
  ) {}

  @Cron('*/15 * * * *')
  async purgeExpiredAssets(batchSize = 100): Promise<CleanupRunResult> {
    const now = new Date();
    const expired = await this.fileAssetRepo.findExpiredActive(now, batchSize);
    if (expired.length === 0) {
      return { scanned: 0, deleted: 0, expiredJobs: 0, failed: 0 };
    }

    const ids = expired.map((asset) => asset.id);
    const publicIds = expired.map((asset) => asset.cloudinaryPublicId);
    const outputIds = expired.filter((a) => a.role === 'output').map((a) => a.id);

    await this.fileAssetRepo.updateStorageStatus(ids, 'deleting');

    try {
      await this.storageProvider.deleteAssets(publicIds);
      const deletedAt = new Date();
      await this.fileAssetRepo.updateStorageStatus(ids, 'deleted', deletedAt);
      const expiredJobs = await this.fileAssetRepo.expireCompletedJobsForOutputFiles(outputIds);

      this.logger.log(
        JSON.stringify({
          event: 'retention_cleanup_completed',
          deletedAssets: ids.length,
          expiredJobs,
        }),
      );

      return {
        scanned: expired.length,
        deleted: ids.length,
        expiredJobs,
        failed: 0,
      };
    } catch (error) {
      await this.fileAssetRepo.updateStorageStatus(ids, 'failed_delete');
      this.logger.error(
        JSON.stringify({
          event: 'retention_cleanup_failed',
          assetCount: ids.length,
          error: (error as Error).message,
        }),
      );

      return {
        scanned: expired.length,
        deleted: 0,
        expiredJobs: 0,
        failed: ids.length,
      };
    }
  }
}
