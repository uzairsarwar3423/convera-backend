import { Global, Module } from '@nestjs/common';
import { DEVICE_REPOSITORY, InMemoryDeviceRepository } from '../devices/device.repository.js';
import { InMemoryJobRepository, JOB_REPOSITORY } from '../jobs/job.repository.js';
import {
  FILE_ASSET_REPOSITORY,
  InMemoryFileAssetRepository,
} from '../uploads/file-asset.repository.js';
import { DatabaseService } from './database.service.js';
import { PostgresDeviceRepository } from './postgres-device.repository.js';
import { PostgresFileAssetRepository } from './postgres-file-asset.repository.js';
import { PostgresJobRepository } from './postgres-job.repository.js';

@Global()
@Module({
  providers: [
    DatabaseService,
    PostgresDeviceRepository,
    PostgresFileAssetRepository,
    PostgresJobRepository,
    {
      provide: DEVICE_REPOSITORY,
      inject: [DatabaseService, PostgresDeviceRepository],
      useFactory: (db: DatabaseService, pgRepo: PostgresDeviceRepository) => {
        return db.isConfigured() ? pgRepo : new InMemoryDeviceRepository();
      },
    },
    {
      provide: FILE_ASSET_REPOSITORY,
      inject: [DatabaseService, PostgresFileAssetRepository],
      useFactory: (db: DatabaseService, pgRepo: PostgresFileAssetRepository) => {
        return db.isConfigured() ? pgRepo : new InMemoryFileAssetRepository();
      },
    },
    {
      provide: JOB_REPOSITORY,
      inject: [DatabaseService, PostgresJobRepository],
      useFactory: (db: DatabaseService, pgRepo: PostgresJobRepository) => {
        return db.isConfigured() ? pgRepo : new InMemoryJobRepository();
      },
    },
  ],
  exports: [DatabaseService, DEVICE_REPOSITORY, FILE_ASSET_REPOSITORY, JOB_REPOSITORY],
})
export class DatabaseModule {}
