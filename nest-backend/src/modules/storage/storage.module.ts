import { Module } from '@nestjs/common';
import { CloudinaryStorageProvider } from './cloudinary-storage.provider.js';
import { STORAGE_PROVIDER } from './storage.interface.js';

@Module({
  providers: [
    CloudinaryStorageProvider,
    {
      provide: STORAGE_PROVIDER,
      useExisting: CloudinaryStorageProvider,
    },
  ],
  exports: [STORAGE_PROVIDER],
})
export class StorageModule {}
