import { Injectable, Logger, ServiceUnavailableException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { v2 as cloudinary } from 'cloudinary';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import type { AppEnv } from '../../config/env.validation.js';
import type {
  SignedDownloadInput,
  StorageProvider,
  UploadPrivateRawInput,
  UploadPrivateRawResult,
} from './storage.interface.js';

@Injectable()
export class CloudinaryStorageProvider implements StorageProvider {
  private readonly logger = new Logger(CloudinaryStorageProvider.name);
  private readonly configured: boolean;

  constructor(private readonly configService: ConfigService<AppEnv, true>) {
    const cloudName = this.configService.get('CLOUDINARY_CLOUD_NAME', { infer: true });
    const apiKey = this.configService.get('CLOUDINARY_API_KEY', { infer: true });
    const apiSecret = this.configService.get('CLOUDINARY_API_SECRET', { infer: true });

    this.configured = Boolean(cloudName && apiKey && apiSecret);
    if (this.configured) {
      cloudinary.config({
        cloud_name: cloudName,
        api_key: apiKey,
        api_secret: apiSecret,
        secure: true,
      });
    }
  }

  async uploadPrivateRaw(input: UploadPrivateRawInput): Promise<UploadPrivateRawResult> {
    this.assertConfigured();

    try {
      return await this.uploadOnce(input);
    } catch (firstErr) {
      this.logger.warn(
        `Retrying Cloudinary upload once after transient error: ${firstErr instanceof Error ? firstErr.message : 'unknown'}`,
      );
      await new Promise((r) => setTimeout(r, 150));
      return this.uploadOnce(input);
    }
  }

  private uploadOnce(input: UploadPrivateRawInput): Promise<UploadPrivateRawResult> {
    return new Promise<UploadPrivateRawResult>((resolve, reject) => {
      const stream = cloudinary.uploader.upload_stream(
        {
          resource_type: 'raw',
          type: 'authenticated',
          public_id: input.publicId,
          overwrite: false,
          unique_filename: false,
        },
        (error, result) => {
          if (error || !result) {
            this.logger.error(
              `Cloudinary upload_stream failed: ${error?.message ?? 'empty result'}`,
            );
            reject(
              new ServiceUnavailableException({
                code: ERROR_CODES.STORAGE_ERROR,
                message: 'Failed to store uploaded file in Cloudinary.',
              }),
            );
            return;
          }
          resolve({
            publicId: result.public_id,
            resourceType: 'raw',
            deliveryType: 'authenticated',
            bytes: result.bytes,
          });
        },
      );
      stream.end(input.buffer);
    });
  }

  getSignedDownloadUrl(input: SignedDownloadInput): string {
    this.assertConfigured();
    const expiresAt = Math.floor(Date.now() / 1000) + input.ttlSeconds;

    return cloudinary.utils.private_download_url(input.publicId, '', {
      resource_type: 'raw',
      type: 'authenticated',
      expires_at: expiresAt,
      attachment: input.attachment ?? true,
    });
  }

  getSignedCdnUrl(input: SignedDownloadInput): string {
    this.assertConfigured();
    return cloudinary.url(input.publicId, {
      resource_type: 'raw',
      type: 'authenticated',
      sign_url: true,
      secure: true,
    });
  }

  async deleteAssets(publicIds: string[]): Promise<void> {
    if (publicIds.length === 0) return;
    this.assertConfigured();

    await cloudinary.api.delete_resources(publicIds, {
      resource_type: 'raw',
      type: 'authenticated',
    });
  }

  private assertConfigured(): void {
    if (!this.configured) {
      throw new ServiceUnavailableException({
        code: ERROR_CODES.STORAGE_ERROR,
        message: 'Cloudinary storage credentials are not configured.',
      });
    }
  }
}
