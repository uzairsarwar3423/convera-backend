import { BadRequestException, PayloadTooLargeException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Test } from '@nestjs/testing';
import { STORAGE_PROVIDER, type StorageProvider } from '../storage/storage.interface.js';
import { ToolsService } from '../tools/tools.service.js';
import { FILE_ASSET_REPOSITORY, InMemoryFileAssetRepository } from './file-asset.repository.js';
import { UploadsService } from './uploads.service.js';

describe('UploadsService', () => {
  let service: UploadsService;
  let repo: InMemoryFileAssetRepository;
  let uploadPrivateRawSpy: ReturnType<typeof vi.fn>;
  let storageMock: StorageProvider;

  beforeEach(async () => {
    repo = new InMemoryFileAssetRepository();
    uploadPrivateRawSpy = vi.fn(async ({ publicId, buffer }: { publicId: string; buffer: Buffer }) => ({
      publicId,
      resourceType: 'raw' as const,
      deliveryType: 'authenticated' as const,
      bytes: buffer.length,
    }));
    storageMock = {
      uploadPrivateRaw: uploadPrivateRawSpy as StorageProvider['uploadPrivateRaw'],
      getSignedDownloadUrl: vi.fn(),
      deleteAssets: vi.fn(),
    };

    const moduleRef = await Test.createTestingModule({
      providers: [
        UploadsService,
        ToolsService,
        {
          provide: ConfigService,
          useValue: {
            get: vi.fn((key: string) => {
              if (key === 'MAX_FILE_SIZE_BYTES') return 1024;
              if (key === 'CLOUDINARY_ROOT_FOLDER') return 'convera/test';
              if (key === 'FILE_RETENTION_HOURS') return 24;
              return undefined;
            }),
          },
        },
        { provide: STORAGE_PROVIDER, useValue: storageMock },
        { provide: FILE_ASSET_REPOSITORY, useValue: repo },
      ],
    }).compile();

    service = moduleRef.get(UploadsService);
  });

  it('validates magic bytes, stores private raw asset, and persists file_assets metadata', async () => {
    const pdfBytes = Buffer.from('%PDF-1.7\n1 0 obj\n<<>>\nendobj\n');
    const res = await service.handleUpload({
      deviceId: '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01',
      toolId: 'pdf-to-word',
      file: {
        originalname: '../secret/Contract 2026.pdf',
        mimetype: 'application/pdf',
        size: pdfBytes.length,
        buffer: pdfBytes,
      },
    });

    expect(res.fileId).toBeDefined();
    expect(res.originalFilename).toBe('Contract_2026.pdf');
    expect(res.extension).toBe('.pdf');
    expect(uploadPrivateRawSpy).toHaveBeenCalledTimes(1);

    const saved = await repo.findById(res.fileId);
    expect(saved?.cloudinaryResourceType).toBe('raw');
    expect(saved?.cloudinaryDeliveryType).toBe('authenticated');
    expect(saved?.cloudinaryPublicId).toMatch(
      /^convera\/test\/8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01\/inputs\/.+\.pdf$/,
    );
  });

  it('rejects oversized files with PayloadTooLargeException', async () => {
    const oversized = Buffer.concat([Buffer.from('%PDF-1.7'), Buffer.alloc(2048)]);
    await expect(
      service.handleUpload({
        deviceId: '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01',
        toolId: 'pdf-to-word',
        file: {
          originalname: 'big.pdf',
          mimetype: 'application/pdf',
          size: oversized.length,
          buffer: oversized,
        },
      }),
    ).rejects.toThrow(PayloadTooLargeException);
  });

  it('rejects mismatched extension or spoofed magic bytes with BadRequestException', async () => {
    const exeBytes = Buffer.from('MZ\x90\x00fake-pdf');
    await expect(
      service.handleUpload({
        deviceId: '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01',
        toolId: 'pdf-to-word',
        file: {
          originalname: 'malware.pdf',
          mimetype: 'application/pdf',
          size: exeBytes.length,
          buffer: exeBytes,
        },
      }),
    ).rejects.toThrow(BadRequestException);
  });
});
