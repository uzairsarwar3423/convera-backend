import {
  ConflictException,
  ForbiddenException,
  UnauthorizedException,
} from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Test } from '@nestjs/testing';
import { createHmac, randomBytes } from 'node:crypto';
import { sha256Hex } from '../../common/crypto/aes-gcm.util.js';
import { DEVICE_REPOSITORY, InMemoryDeviceRepository } from './device.repository.js';
import { DevicesService } from './devices.service.js';

describe('DevicesService', () => {
  let service: DevicesService;
  let repo: InMemoryDeviceRepository;
  let encKey = randomBytes(32).toString('hex');
  const deviceId = '8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01';
  const secretHash = sha256Hex('device-secret-token-xyz');

  beforeEach(async () => {
    repo = new InMemoryDeviceRepository();
    const moduleRef = await Test.createTestingModule({
      providers: [
        DevicesService,
        { provide: DEVICE_REPOSITORY, useValue: repo },
        {
          provide: ConfigService,
          useValue: {
            get: vi.fn((key: string) => {
              if (key === 'DEVICE_SECRET_ENCRYPTION_KEY') return encKey;
              if (key === 'DEVICE_HMAC_WINDOW_SECONDS') return 300;
              return undefined;
            }),
          },
        },
      ],
    }).compile();

    service = moduleRef.get(DevicesService);
  });

  function sign(method: string, path: string, timestamp: string, body = ''): string {
    const bodyHash = sha256Hex(body);
    const msg = `${method.toUpperCase()}\n${path}\n${timestamp}\n${bodyHash}`;
    return createHmac('sha256', secretHash).update(msg).digest('hex');
  }

  it('registers a new device and verifies valid HMAC requests', async () => {
    const reg = await service.registerDevice({
      deviceId,
      secretHash,
      platform: 'ios',
      appVersion: '1.0.0',
    });
    expect(reg.isNew).toBe(true);

    const ts = String(Date.now());
    const signature = sign('GET', '/api/v1/devices/me', ts);
    const verified = await service.verifyHmacRequest({
      deviceId,
      timestampHeader: ts,
      signatureHeader: signature,
      method: 'GET',
      path: '/api/v1/devices/me',
    });
    expect(verified.deviceId).toBe(deviceId);
    expect(verified.platform).toBe('ios');
  });

  it('rejects re-registration with a mismatched secretHash (409 Conflict)', async () => {
    await service.registerDevice({
      deviceId,
      secretHash,
      platform: 'ios',
      appVersion: '1.0.0',
    });

    await expect(
      service.registerDevice({
        deviceId,
        secretHash: sha256Hex('attacker-secret'),
        platform: 'android',
        appVersion: '1.0.0',
      }),
    ).rejects.toThrow(ConflictException);
  });

  it('rejects expired timestamps and tampered signatures', async () => {
    await service.registerDevice({
      deviceId,
      secretHash,
      platform: 'android',
      appVersion: '1.0.0',
    });

    const staleTs = String(Date.now() - 400_000);
    await expect(
      service.verifyHmacRequest({
        deviceId,
        timestampHeader: staleTs,
        signatureHeader: sign('GET', '/api/v1/devices/me', staleTs),
        method: 'GET',
        path: '/api/v1/devices/me',
      }),
    ).rejects.toThrow(UnauthorizedException);

    const freshTs = String(Date.now());
    await expect(
      service.verifyHmacRequest({
        deviceId,
        timestampHeader: freshTs,
        signatureHeader: sha256Hex('wrong-signature'),
        method: 'GET',
        path: '/api/v1/devices/me',
      }),
    ).rejects.toThrow(UnauthorizedException);
  });

  it('rejects blocked devices with ForbiddenException', async () => {
    await service.registerDevice({
      deviceId,
      secretHash,
      platform: 'ios',
      appVersion: '1.0.0',
    });
    const stored = await repo.findById(deviceId);
    if (!stored) throw new Error('Expected stored device');
    stored.isBlocked = true;
    await repo.save(stored);

    const ts = String(Date.now());
    await expect(
      service.verifyHmacRequest({
        deviceId,
        timestampHeader: ts,
        signatureHeader: sign('GET', '/api/v1/devices/me', ts),
        method: 'GET',
        path: '/api/v1/devices/me',
      }),
    ).rejects.toThrow(ForbiddenException);
  });

  it('re-encrypts stored signing key when verified device re-registers under a rotated key', async () => {
    await service.registerDevice({
      deviceId,
      secretHash,
      platform: 'unknown',
      appVersion: '1.0.0',
    });

    // Rotate DEVICE_SECRET_ENCRYPTION_KEY cleanly (e.g. dev -> prod key mismatch on shared DB)
    encKey = randomBytes(32).toString('hex');

    const ts1 = String(Date.now());
    await expect(
      service.verifyHmacRequest({
        deviceId,
        timestampHeader: ts1,
        signatureHeader: sign('POST', '/api/v1/uploads', ts1),
        method: 'POST',
        path: '/api/v1/uploads',
      }),
    ).rejects.toThrow(UnauthorizedException);

    // Re-registering with matching secretHash re-encrypts the signing key with the new server key
    const rereg = await service.registerDevice({
      deviceId,
      secretHash,
      platform: 'unknown',
      appVersion: '1.0.0',
    });
    expect(rereg.isNew).toBe(false);

    const ts2 = String(Date.now());
    const verified = await service.verifyHmacRequest({
      deviceId,
      timestampHeader: ts2,
      signatureHeader: sign('POST', '/api/v1/uploads', ts2),
      method: 'POST',
      path: '/api/v1/uploads',
    });
    expect(verified.deviceId).toBe(deviceId);
  });
});
