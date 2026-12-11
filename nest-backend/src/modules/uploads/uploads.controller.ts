import {
  BadRequestException,
  Controller,
  HttpCode,
  HttpStatus,
  Post,
  Req,
  UploadedFile,
  UseGuards,
  UseInterceptors,
  Body,
} from '@nestjs/common';
import { FileInterceptor } from '@nestjs/platform-express';
import { ApiBody, ApiConsumes, ApiHeader, ApiOperation, ApiTags } from '@nestjs/swagger';
import { Throttle } from '@nestjs/throttler';
import { memoryStorage } from 'multer';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { okResponse } from '../../common/utils/api-response.util.js';
import {
  DeviceHmacGuard,
  type DeviceAuthenticatedRequest,
} from '../devices/guards/device-hmac.guard.js';
import { UploadsService, type UploadedBinaryFile } from './uploads.service.js';

@ApiTags('Uploads')
@Controller('uploads')
@UseGuards(DeviceHmacGuard)
export class UploadsController {
  constructor(private readonly uploadsService: UploadsService) {}

  @Post()
  @HttpCode(HttpStatus.CREATED)
  @Throttle({ short: { limit: 20, ttl: 60_000 } })
  @ApiOperation({
    summary: 'Upload and validate a private input document before creating a conversion job',
  })
  @ApiConsumes('multipart/form-data')
  @ApiHeader({ name: 'X-Device-Id', required: true })
  @ApiHeader({ name: 'X-Device-Timestamp', required: true })
  @ApiHeader({ name: 'X-Device-Signature', required: true })
  @ApiBody({
    schema: {
      type: 'object',
      required: ['toolId', 'file'],
      properties: {
        toolId: { type: 'string', example: 'pdf-to-word' },
        file: { type: 'string', format: 'binary' },
      },
    },
  })
  @UseInterceptors(
    FileInterceptor('file', {
      storage: memoryStorage(),
      limits: {
        files: 1,
        fileSize: 50 * 1024 * 1024, // Hard memory cap before UploadsService enforces plan limit
      },
    }),
  )
  async uploadFile(
    @UploadedFile() file: UploadedBinaryFile | undefined,
    @Body('toolId') toolId: string | undefined,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    if (!toolId || typeof toolId !== 'string') {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: 'Field "toolId" is required.',
      });
    }

    const deviceId = req.device?.deviceId;
    if (!deviceId) {
      throw new BadRequestException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Authenticated device context missing.',
      });
    }

    const result = await this.uploadsService.handleUpload({
      deviceId,
      toolId: toolId.trim(),
      file,
    });

    return okResponse(result, req);
  }
}
