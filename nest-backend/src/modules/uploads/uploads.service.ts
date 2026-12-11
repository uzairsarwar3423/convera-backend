import {
  BadRequestException,
  Inject,
  Injectable,
  PayloadTooLargeException,
} from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { randomUUID } from 'node:crypto';
import { extname } from 'node:path';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { sha256Hex } from '../../common/crypto/aes-gcm.util.js';
import type { AppEnv } from '../../config/env.validation.js';
import { STORAGE_PROVIDER, type StorageProvider } from '../storage/storage.interface.js';
import { ToolsService } from '../tools/tools.service.js';
import {
  FILE_ASSET_REPOSITORY,
  type FileAssetRecord,
  type FileAssetRepository,
} from './file-asset.repository.js';
import { sanitizeFilename, validateMagicBytes } from './magic-bytes.util.js';

export interface UploadedBinaryFile {
  originalname: string;
  mimetype: string;
  size: number;
  buffer: Buffer;
}

@Injectable()
export class UploadsService {
  constructor(
    private readonly toolsService: ToolsService,
    private readonly configService: ConfigService<AppEnv, true>,
    @Inject(STORAGE_PROVIDER)
    private readonly storageProvider: StorageProvider,
    @Inject(FILE_ASSET_REPOSITORY)
    private readonly fileAssetRepo: FileAssetRepository,
  ) {}

  async handleUpload(input: {
    deviceId: string;
    toolId: string;
    file?: UploadedBinaryFile;
  }) {
    if (!input.file || input.file.buffer.length === 0 || input.file.size <= 0) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: 'A non-empty file is required.',
      });
    }

    const tool = this.toolsService.getToolById(input.toolId);
    const maxBytes = this.configService.get('MAX_FILE_SIZE_BYTES', { infer: true });

    if (input.file.size > maxBytes || input.file.buffer.length > maxBytes) {
      throw new PayloadTooLargeException({
        code: ERROR_CODES.FILE_TOO_LARGE,
        message: `Uploaded file exceeds the ${maxBytes} byte maximum limit.`,
        details: {
          maxBytes,
          receivedBytes: input.file.size,
        },
      });
    }

    const sanitizedName = sanitizeFilename(input.file.originalname);
    const ext = extname(sanitizedName).toLowerCase();

    if (!ext || !tool.acceptedExtensions.includes(ext)) {
      throw new BadRequestException({
        code: ERROR_CODES.UNSUPPORTED_FORMAT,
        message: `Extension "${ext || '(none)'}" is not accepted by tool "${tool.id}".`,
        details: {
          acceptedExtensions: tool.acceptedExtensions,
        },
      });
    }

    const magicCheck = validateMagicBytes(input.file.buffer, ext);
    if (!magicCheck.valid) {
      throw new BadRequestException({
        code: ERROR_CODES.INVALID_FILE_FORMAT,
        message: `File binary signature mismatch: ${magicCheck.reason}`,
      });
    }

    const fileId = randomUUID();
    const rootFolder = this.configService.get('CLOUDINARY_ROOT_FOLDER', { infer: true });
    const retentionHours = this.configService.get('FILE_RETENTION_HOURS', { infer: true });
    const publicId = `${rootFolder}/${input.deviceId}/inputs/${fileId}${ext}`;
    const sha256Checksum = sha256Hex(input.file.buffer);
    const now = new Date();
    const expiresAt = new Date(now.getTime() + retentionHours * 3600 * 1000);

    const stored = await this.storageProvider.uploadPrivateRaw({
      buffer: input.file.buffer,
      publicId,
    });

    const record: FileAssetRecord = {
      id: fileId,
      deviceId: input.deviceId,
      role: 'input',
      originalFilename: input.file.originalname.slice(0, 255),
      sanitizedFilename: sanitizedName,
      extension: ext,
      mimeType: input.file.mimetype || tool.acceptedMimeTypes[0] || 'application/octet-stream',
      sizeBytes: stored.bytes,
      pageCount: null,
      sha256Checksum,
      cloudinaryPublicId: stored.publicId,
      cloudinaryResourceType: stored.resourceType,
      cloudinaryDeliveryType: stored.deliveryType,
      storageStatus: 'active',
      expiresAt,
      deletedAt: null,
      createdAt: now,
    };

    await this.fileAssetRepo.create(record);

    return {
      fileId: record.id,
      originalFilename: record.sanitizedFilename,
      extension: record.extension,
      mimeType: record.mimeType,
      sizeBytes: record.sizeBytes,
      pageCount: record.pageCount,
      expiresAt: record.expiresAt.toISOString(),
    };
  }
}
