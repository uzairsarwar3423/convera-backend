import {
  BadRequestException,
  Controller,
  Get,
  Param,
  ParseIntPipe,
  ParseUUIDPipe,
  Query,
  Res,
} from '@nestjs/common';
import { ApiOperation, ApiTags } from '@nestjs/swagger';
import { SkipThrottle } from '@nestjs/throttler';
import type { Response } from 'express';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { JobsService } from './jobs.service.js';

/**
 * Serves cryptographically signed, short-lived WebP preview page buffers directly from Redis
 * so mobile and web `<Image>` tags render converted documents at local-network speed.
 */
@ApiTags('Jobs')
@SkipThrottle()
@Controller('preview-pages')
export class PreviewPagesController {
  constructor(private readonly jobsService: JobsService) {}

  @Get(':jobId/:pageNumber')
  @ApiOperation({ summary: 'Stream a signed preview page image for a completed job' })
  async getPreviewPage(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Param('pageNumber', ParseIntPipe) pageNumber: number,
    @Query('exp') expRaw: string | undefined,
    @Query('sig') sigRaw: string | undefined,
    @Res() res: Response,
  ): Promise<void> {
    if (!expRaw || !sigRaw || pageNumber < 1 || pageNumber > 200) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: 'Invalid preview page request parameters.',
      });
    }

    const buffer = await this.jobsService.getSignedPreviewPageBuffer(
      jobId,
      pageNumber,
      expRaw,
      sigRaw,
    );

    res.setHeader('Content-Type', 'image/webp');
    res.setHeader('Cache-Control', 'private, max-age=3600');
    res.setHeader('Cross-Origin-Resource-Policy', 'cross-origin');
    res.setHeader('Access-Control-Allow-Origin', '*');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    res.send(buffer);
  }
}
