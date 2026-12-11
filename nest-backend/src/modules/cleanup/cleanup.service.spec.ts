import { Test } from '@nestjs/testing';
import { STORAGE_PROVIDER, type StorageProvider } from '../storage/storage.interface.js';
import {
  FILE_ASSET_REPOSITORY,
  InMemoryFileAssetRepository,
  type FileAssetRecord,
} from '../uploads/file-asset.repository.js';
import { CleanupService } from './cleanup.service.js';

describe('CleanupService', () => {
  let service: CleanupService;
  let repo: InMemoryFileAssetRepository;
  let deleteAssetsSpy: ReturnType<typeof vi.fn>;
  let storageMock: StorageProvider;

  const makeAsset = (id: string, expiresOffsetMs: number): FileAssetRecord => ({
    id,
    deviceId: '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01',
    role: 'output',
    originalFilename: 'out.pdf',
    sanitizedFilename: 'out.pdf',
    extension: '.pdf',
    mimeType: 'application/pdf',
    sizeBytes: 1200,
    pageCount: 1,
    sha256Checksum: 'abc',
    cloudinaryPublicId: `convera/test/dev/outputs/${id}.pdf`,
    cloudinaryResourceType: 'raw',
    cloudinaryDeliveryType: 'authenticated',
    storageStatus: 'active',
    expiresAt: new Date(Date.now() + expiresOffsetMs),
    deletedAt: null,
    createdAt: new Date(Date.now() - 86_400_000),
  });

  beforeEach(async () => {
    repo = new InMemoryFileAssetRepository();
    deleteAssetsSpy = vi.fn().mockResolvedValue(undefined);
    storageMock = {
      uploadPrivateRaw: vi.fn(),
      getSignedDownloadUrl: vi.fn(),
      deleteAssets: deleteAssetsSpy as StorageProvider['deleteAssets'],
    };

    const moduleRef = await Test.createTestingModule({
      providers: [
        CleanupService,
        { provide: FILE_ASSET_REPOSITORY, useValue: repo },
        { provide: STORAGE_PROVIDER, useValue: storageMock },
      ],
    }).compile();

    service = moduleRef.get(CleanupService);
  });

  it('deletes expired assets from storage and marks records deleted', async () => {
    await repo.create(makeAsset('expired-1', -60_000));
    await repo.create(makeAsset('fresh-1', 60_000));

    const summary = await service.purgeExpiredAssets();
    expect(summary.scanned).toBe(1);
    expect(summary.deleted).toBe(1);
    expect(summary.failed).toBe(0);
    expect(deleteAssetsSpy).toHaveBeenCalledWith(['convera/test/dev/outputs/expired-1.pdf']);

    expect((await repo.findById('expired-1'))?.storageStatus).toBe('deleted');
    expect((await repo.findById('fresh-1'))?.storageStatus).toBe('active');
  });

  it('marks assets failed_delete when storage deletion throws', async () => {
    await repo.create(makeAsset('expired-2', -60_000));
    deleteAssetsSpy.mockRejectedValueOnce(new Error('Cloudinary timeout'));

    const summary = await service.purgeExpiredAssets();
    expect(summary.failed).toBe(1);
    expect((await repo.findById('expired-2'))?.storageStatus).toBe('failed_delete');
  });
});
