import {
  BadRequestException,
  Body,
  Controller,
  Delete,
  Get,
  Headers,
  HttpCode,
  HttpStatus,
  Param,
  ParseUUIDPipe,
  Post,
  Query,
  Req,
  UseGuards,
} from '@nestjs/common';
import { ApiHeader, ApiOperation, ApiQuery, ApiTags } from '@nestjs/swagger';
import { Throttle } from '@nestjs/throttler';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { okResponse } from '../../common/utils/api-response.util.js';
import {
  DeviceHmacGuard,
  type DeviceAuthenticatedRequest,
} from '../devices/guards/device-hmac.guard.js';
import { CreateJobDto } from './dto/create-job.dto.js';
import type { JobStatus } from './job.repository.js';
import { JobsService } from './jobs.service.js';

const VALID_STATUSES = new Set<JobStatus>([
  'queued',
  'processing',
  'completed',
  'failed',
  'cancelled',
  'expired',
]);

@ApiTags('Jobs')
@Controller('jobs')
@UseGuards(DeviceHmacGuard)
@ApiHeader({ name: 'X-Device-Id', required: true })
@ApiHeader({ name: 'X-Device-Timestamp', required: true })
@ApiHeader({ name: 'X-Device-Signature', required: true })
export class JobsController {
  constructor(private readonly jobsService: JobsService) {}

  @Post()
  @HttpCode(HttpStatus.ACCEPTED)
  @Throttle({ short: { limit: 15, ttl: 60_000 } })
  @ApiOperation({ summary: 'Create and enqueue an asynchronous conversion job' })
  @ApiHeader({ name: 'Idempotency-Key', required: false })
  async createJob(
    @Body() dto: CreateJobDto,
    @Headers('idempotency-key') idempotencyKey: string | undefined,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    const result = await this.jobsService.createJob(
      req.device!.deviceId,
      dto,
      idempotencyKey?.trim() || undefined,
    );
    return okResponse(result, req);
  }

  @Get()
  @ApiOperation({ summary: 'List device conversion history with cursor pagination' })
  @ApiQuery({ name: 'limit', required: false, example: 20 })
  @ApiQuery({ name: 'cursor', required: false, description: 'ISO-8601 timestamp cursor' })
  @ApiQuery({
    name: 'status',
    required: false,
    enum: ['queued', 'processing', 'completed', 'failed', 'cancelled', 'expired'],
  })
  async listJobs(
    @Query('limit') limitRaw?: string,
    @Query('cursor') cursorRaw?: string,
    @Query('status') statusRaw?: string,
    @Req() req?: DeviceAuthenticatedRequest,
  ) {
    const limit = limitRaw ? Number(limitRaw) : 20;
    if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: 'Query parameter "limit" must be an integer between 1 and 50.',
      });
    }

    let cursor: Date | undefined;
    if (cursorRaw) {
      const parsed = new Date(cursorRaw);
      if (Number.isNaN(parsed.getTime())) {
        throw new BadRequestException({
          code: ERROR_CODES.VALIDATION_ERROR,
          message: 'Query parameter "cursor" must be a valid ISO-8601 timestamp.',
        });
      }
      cursor = parsed;
    }

    if (statusRaw && !VALID_STATUSES.has(statusRaw as JobStatus)) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: `Invalid status filter "${statusRaw}".`,
      });
    }

    const result = await this.jobsService.listJobs(req!.device!.deviceId, {
      limit,
      cursor,
      status: statusRaw as JobStatus | undefined,
    });
    return okResponse(result, req);
  }

  @Get(':jobId')
  @ApiOperation({ summary: 'Get current job stage, status, and output metadata (polling fallback)' })
  async getJob(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    return okResponse(await this.jobsService.getJob(req.device!.deviceId, jobId), req);
  }

  @Get(':jobId/download')
  @Throttle({ short: { limit: 30, ttl: 60_000 } })
  @ApiOperation({ summary: 'Generate a high-speed signed download URL for a completed job' })
  async downloadJob(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    const rawProto = req.headers['x-forwarded-proto'];
    const proto = (Array.isArray(rawProto) ? rawProto[0] : rawProto)?.split(',')[0]?.trim() || req.protocol || 'https';
    const rawHost = req.headers['x-forwarded-host'] ?? req.headers.host;
    const host = (Array.isArray(rawHost) ? rawHost[0] : rawHost)?.split(',')[0]?.trim();
    const apiBasePath = (req.originalUrl?.split('/jobs/')[0] ?? '/api/v1').replace(/\/+$/, '');
    const publicApiBaseUrl = host ? `${proto}://${host}${apiBasePath}` : undefined;

    return okResponse(
      await this.jobsService.getDownloadInfo(req.device!.deviceId, jobId, publicApiBaseUrl),
      req,
    );
  }

  @Get(':jobId/preview')
  @Throttle({ short: { limit: 90, ttl: 60_000 } })
  @ApiOperation({ summary: 'Generate or retrieve signed in-app preview pages for a completed job' })
  async previewJobGet(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Query('upto') uptoRaw: string | undefined,
    @Query('from') fromRaw: string | undefined,
    @Query('to') toRaw: string | undefined,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    const upto = uptoRaw ? Number(uptoRaw) : undefined;
    const fromPage = fromRaw ? Number(fromRaw) : undefined;
    const toPage = toRaw ? Number(toRaw) : undefined;
    return okResponse(
      await this.jobsService.getPreviewInfo(
        req.device!.deviceId,
        jobId,
        undefined,
        upto,
        fromPage,
        toPage,
      ),
      req,
    );
  }

  @Post(':jobId/preview')
  @HttpCode(HttpStatus.OK)
  @Throttle({ short: { limit: 90, ttl: 60_000 } })
  @ApiOperation({ summary: 'Generate signed in-app preview pages (with optional PDF unlock password)' })
  async previewJobPost(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Body() body: { password?: string; upto?: number; from?: number; to?: number } | undefined,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    const pwd = typeof body?.password === 'string' ? body.password : undefined;
    const upto = typeof body?.upto === 'number' ? body.upto : undefined;
    const fromPage = typeof body?.from === 'number' ? body.from : undefined;
    const toPage = typeof body?.to === 'number' ? body.to : undefined;
    return okResponse(
      await this.jobsService.getPreviewInfo(
        req.device!.deviceId,
        jobId,
        pwd,
        upto,
        fromPage,
        toPage,
      ),
      req,
    );
  }

  @Post(':jobId/cancel')
  @HttpCode(HttpStatus.OK)
  @ApiOperation({ summary: 'Cancel a queued or running conversion job' })
  async cancelJob(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    return okResponse(await this.jobsService.cancelJob(req.device!.deviceId, jobId), req);
  }

  @Post(':jobId/retry')
  @HttpCode(HttpStatus.ACCEPTED)
  @ApiOperation({ summary: 'Retry a failed job whose input files have not expired' })
  async retryJob(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    return okResponse(await this.jobsService.retryJob(req.device!.deviceId, jobId), req);
  }

  @Delete(':jobId')
  @ApiOperation({ summary: 'Delete a job record and immediately purge unshared Cloudinary assets' })
  async deleteJob(
    @Param('jobId', new ParseUUIDPipe({ version: '4' })) jobId: string,
    @Req() req: DeviceAuthenticatedRequest,
  ) {
    return okResponse(await this.jobsService.deleteJob(req.device!.deviceId, jobId), req);
  }
}
