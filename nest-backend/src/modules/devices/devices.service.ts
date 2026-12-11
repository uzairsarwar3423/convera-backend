import {
  ConflictException,
  ForbiddenException,
  Inject,
  Injectable,
  UnauthorizedException,
} from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { createHmac, timingSafeEqual } from 'node:crypto';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { decryptAesGcm, encryptAesGcm, sha256Hex } from '../../common/crypto/aes-gcm.util.js';
import type { AppEnv } from '../../config/env.validation.js';
import {
  DEVICE_REPOSITORY,
  type DevicePlatform,
  type DeviceRecord,
  type DeviceRepository,
} from './device.repository.js';

export interface VerifyHmacInput {
  deviceId?: string;
  timestampHeader?: string;
  signatureHeader?: string;
  method: string;
  path: string;
  rawBody?: Buffer;
}

export interface AuthenticatedDevice {
  deviceId: string;
  platform: DevicePlatform;
  appVersion: string;
  lastSeenAt: Date;
}

const UUID_V4_REGEX = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const HEX_64_REGEX = /^[0-9a-f]{64}$/i;

@Injectable()
export class DevicesService {
  constructor(
    @Inject(DEVICE_REPOSITORY)
    private readonly deviceRepo: DeviceRepository,
    private readonly configService: ConfigService<AppEnv, true>,
  ) {}

  async registerDevice(input: {
    deviceId: string;
    secretHash: string;
    platform: DevicePlatform;
    appVersion: string;
  }) {
    const normalizedSecret = input.secretHash.toLowerCase();
    const secretDigest = sha256Hex(normalizedSecret);
    const encKey = this.configService.get('DEVICE_SECRET_ENCRYPTION_KEY', { infer: true });

    const existing = await this.deviceRepo.findById(input.deviceId);
    const now = new Date();

    if (existing) {
      const sameSecret = this.constantTimeEqualsHex(existing.secretDigest, secretDigest);
      if (!sameSecret) {
        throw new ConflictException({
          code: ERROR_CODES.DEVICE_CONFLICT,
          message: 'Device ID is already registered with a different credential.',
        });
      }
      if (existing.isBlocked) {
        throw new ForbiddenException({
          code: ERROR_CODES.DEVICE_BLOCKED,
          message: 'This device has been blocked due to abuse policy violations.',
        });
      }

      const updated: DeviceRecord = {
        ...existing,
        encryptedSigningKey: encryptAesGcm(normalizedSecret, encKey),
        platform: input.platform,
        appVersion: input.appVersion,
        lastSeenAt: now,
      };
      await this.deviceRepo.save(updated);

      return {
        deviceId: updated.id,
        registeredAt: updated.createdAt.toISOString(),
        isNew: false,
      };
    }

    const record: DeviceRecord = {
      id: input.deviceId,
      secretDigest,
      encryptedSigningKey: encryptAesGcm(normalizedSecret, encKey),
      platform: input.platform,
      appVersion: input.appVersion,
      isBlocked: false,
      lastSeenAt: now,
      createdAt: now,
    };

    await this.deviceRepo.save(record);

    return {
      deviceId: record.id,
      registeredAt: record.createdAt.toISOString(),
      isNew: true,
    };
  }

  async verifyHmacRequest(input: VerifyHmacInput): Promise<AuthenticatedDevice> {
    if (
      !input.deviceId ||
      !UUID_V4_REGEX.test(input.deviceId) ||
      !input.timestampHeader ||
      !input.signatureHeader ||
      !HEX_64_REGEX.test(input.signatureHeader)
    ) {
      throw new UnauthorizedException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Missing or malformed device authentication headers.',
      });
    }

    const timestampMs = Number(input.timestampHeader);
    if (!Number.isFinite(timestampMs)) {
      throw new UnauthorizedException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Invalid X-Device-Timestamp header.',
      });
    }

    const maxSkewMs =
      this.configService.get('DEVICE_HMAC_WINDOW_SECONDS', { infer: true }) * 1000;
    if (Math.abs(Date.now() - timestampMs) > maxSkewMs) {
      throw new UnauthorizedException({
        code: ERROR_CODES.TIMESTAMP_EXPIRED,
        message: 'Request timestamp is outside the allowed clock-skew window.',
      });
    }

    const device = await this.deviceRepo.findById(input.deviceId);
    if (!device) {
      throw new UnauthorizedException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Unknown or unregistered device identity.',
      });
    }

    if (device.isBlocked) {
      throw new ForbiddenException({
        code: ERROR_CODES.DEVICE_BLOCKED,
        message: 'This device has been blocked due to abuse policy violations.',
      });
    }

    const encKey = this.configService.get('DEVICE_SECRET_ENCRYPTION_KEY', { infer: true });
    let signingKey: string;
    try {
      signingKey = decryptAesGcm(device.encryptedSigningKey, encKey);
    } catch {
      throw new UnauthorizedException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Stored device credential could not be decrypted; please re-register device.',
      });
    }
    const bodyHash = sha256Hex(input.rawBody ?? Buffer.alloc(0));
    const canonicalMessage = `${input.method.toUpperCase()}\n${input.path}\n${input.timestampHeader}\n${bodyHash}`;
    const expectedSig = createHmac('sha256', signingKey).update(canonicalMessage).digest('hex');

    if (!this.constantTimeEqualsHex(expectedSig, input.signatureHeader.toLowerCase())) {
      throw new UnauthorizedException({
        code: ERROR_CODES.INVALID_SIGNATURE,
        message: 'Device request signature verification failed.',
      });
    }

    const now = new Date();
    void this.deviceRepo.touchLastSeen(device.id, now).catch(() => undefined);

    return {
      deviceId: device.id,
      platform: device.platform,
      appVersion: device.appVersion,
      lastSeenAt: now,
    };
  }

  private constantTimeEqualsHex(a: string, b: string): boolean {
    if (a.length !== b.length) {
      return false;
    }
    return timingSafeEqual(Buffer.from(a, 'hex'), Buffer.from(b, 'hex'));
  }
}
