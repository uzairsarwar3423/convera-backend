import {
  BadRequestException,
  Controller,
  Get,
  Headers,
  Param,
  ParseUUIDPipe,
  Query,
  Res,
} from '@nestjs/common';
import { ApiOperation, ApiTags } from '@nestjs/swagger';
import { SkipThrottle } from '@nestjs/throttler';
import type { Response } from 'express';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { JobsService } from './jobs.service.js';

function sanitizeAsciiFilename(filename: string): string {
  const cleaned = filename.replace(/[^\x20-\x7E]/g, '_').replace(/["\\;\r\n]/g, '_');
  return cleaned.trim() || 'download';
}

function parseSingleByteRange(
  rangeHeader: string | undefined,
  totalBytes: number,
): { start: number; end: number } | null {
  if (!rangeHeader || totalBytes <= 0) return null;
  const match = /^bytes=(\d*)-(\d*)$/i.exec(rangeHeader.trim());
  if (!match) return null;

  const rawStart = match[1];
  const rawEnd = match[2];
  if (!rawStart && !rawEnd) return null;

  let start = rawStart ? Number(rawStart) : 0;
  let end = rawEnd ? Number(rawEnd) : totalBytes - 1;

  if (!rawStart && rawEnd) {
    const suffixLength = Number(rawEnd);
    if (!Number.isFinite(suffixLength) || suffixLength <= 0) return null;
    start = Math.max(0, totalBytes - suffixLength);
    end = totalBytes - 1;
  }

  if (
    !Number.isInteger(start) ||
    !Number.isInteger(end) ||
    start < 0 ||
    end < start ||
    start >= totalBytes
  ) {
    return null;
  }

  return { start, end: Math.min(end, totalBytes - 1) };
}

/**
 * Serves cryptographically signed converted output files directly from the VPS Redis hot cache
 * (or streams from Cloudinary CDN on cache miss) with HTTP byte-range & zero proxy buffering.
 */
@ApiTags('Jobs')
@SkipThrottle()
@Controller('output-files')
export class OutputFilesController {
  constructor(private readonly jobsService: JobsService) {}

  @Get(':jobId')
  @ApiOperation({ summary: 'Download a converted output file via short-lived HMAC signature' })
  async getOutputFile(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Query('exp') expRaw: string | undefined,
    @Query('sig') sigRaw: string | undefined,
    @Headers('range') rangeHeader: string | undefined,
    @Res() res: Response,
  ): Promise<void> {
    if (!expRaw || !sigRaw) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: 'Invalid output download parameters.',
      });
    }

    const payload = await this.jobsService.getSignedOutputDownloadPayload(jobId, expRaw, sigRaw);
    const asciiName = sanitizeAsciiFilename(payload.filename);
    const encodedUtf8Name = encodeURIComponent(payload.filename);

    res.setHeader('Content-Type', payload.mimeType || 'application/octet-stream');
    res.setHeader(
      'Content-Disposition',
      `attachment; filename="${asciiName}"; filename*=UTF-8''${encodedUtf8Name}`,
    );
    res.setHeader('Accept-Ranges', 'bytes');
    res.setHeader('Cache-Control', 'private, max-age=900');
    res.setHeader('X-Accel-Buffering', 'no');
    res.setHeader('Cross-Origin-Resource-Policy', 'cross-origin');
    res.setHeader('Access-Control-Allow-Origin', '*');
    res.setHeader('X-Content-Type-Options', 'nosniff');

    if (payload.kind === 'buffer') {
      const total = payload.buffer.length;
      const range = parseSingleByteRange(rangeHeader, total);
      if (range) {
        const chunk = payload.buffer.subarray(range.start, range.end + 1);
        res.status(206);
        res.setHeader('Content-Range', `bytes ${range.start}-${range.end}/${total}`);
        res.setHeader('Content-Length', String(chunk.length));
        res.send(chunk);
        return;
      }

      res.setHeader('Content-Length', String(total));
      res.status(200).send(payload.buffer);
      return;
    }

    if (typeof payload.contentLength === 'number' && payload.contentLength > 0) {
      res.setHeader('Content-Length', String(payload.contentLength));
    }

    await new Promise<void>((resolve, reject) => {
      payload.stream.on('error', (err) => {
        if (!res.headersSent) {
          reject(err);
        } else {
          res.destroy(err instanceof Error ? err : undefined);
          resolve();
        }
      });
      res.on('close', resolve);
      res.on('finish', resolve);
      payload.stream.pipe(res);
    });
  }
}
