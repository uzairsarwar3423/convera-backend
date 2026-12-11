import { ServiceUnavailableException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Test } from '@nestjs/testing';
import { CloudinaryStorageProvider } from './cloudinary-storage.provider.js';

describe('CloudinaryStorageProvider', () => {
  it('throws ServiceUnavailableException when credentials are not configured', async () => {
    const moduleRef = await Test.createTestingModule({
      providers: [
        CloudinaryStorageProvider,
        {
          provide: ConfigService,
          useValue: {
            get: vi.fn().mockReturnValue(undefined),
          },
        },
      ],
    }).compile();

    const provider = moduleRef.get(CloudinaryStorageProvider);

    await expect(
      provider.uploadPrivateRaw({
        buffer: Buffer.from('%PDF-1.7'),
        publicId: 'convera/dev/test.pdf',
      }),
    ).rejects.toThrow(ServiceUnavailableException);

    expect(() =>
      provider.getSignedDownloadUrl({
        publicId: 'convera/dev/test.pdf',
        ttlSeconds: 900,
      }),
    ).toThrow(ServiceUnavailableException);
  });
});
