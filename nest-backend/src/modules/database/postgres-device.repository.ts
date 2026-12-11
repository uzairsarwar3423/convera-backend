import { Injectable } from '@nestjs/common';
import type {
  DevicePlatform,
  DeviceRecord,
  DeviceRepository,
} from '../devices/device.repository.js';
import { DatabaseService } from './database.service.js';

interface DeviceRow {
  id: string;
  secret_digest: string;
  encrypted_signing_key: string;
  platform: DevicePlatform;
  app_version: string;
  is_blocked: boolean;
  last_seen_at: Date;
  created_at: Date;
}

@Injectable()
export class PostgresDeviceRepository implements DeviceRepository {
  constructor(private readonly db: DatabaseService) {}

  async findById(deviceId: string): Promise<DeviceRecord | null> {
    const res = await this.db.query<DeviceRow>(
      `SELECT id, secret_digest, encrypted_signing_key, platform, app_version, is_blocked, last_seen_at, created_at
       FROM devices
       WHERE id = $1`,
      [deviceId],
    );
    const row = res.rows[0];
    return row ? this.mapRow(row) : null;
  }

  async save(record: DeviceRecord): Promise<DeviceRecord> {
    const res = await this.db.query<DeviceRow>(
      `INSERT INTO devices (
         id, secret_digest, encrypted_signing_key, platform, app_version, is_blocked, last_seen_at, created_at
       )
       VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
       ON CONFLICT (id) DO UPDATE SET
         encrypted_signing_key = EXCLUDED.encrypted_signing_key,
         platform = EXCLUDED.platform,
         app_version = EXCLUDED.app_version,
         is_blocked = EXCLUDED.is_blocked,
         last_seen_at = EXCLUDED.last_seen_at
       RETURNING id, secret_digest, encrypted_signing_key, platform, app_version, is_blocked, last_seen_at, created_at`,
      [
        record.id,
        record.secretDigest,
        record.encryptedSigningKey,
        record.platform,
        record.appVersion,
        record.isBlocked,
        record.lastSeenAt,
        record.createdAt,
      ],
    );
    return this.mapRow(res.rows[0]);
  }

  async touchLastSeen(deviceId: string, seenAt: Date): Promise<void> {
    await this.db.query(`UPDATE devices SET last_seen_at = $2 WHERE id = $1`, [
      deviceId,
      seenAt,
    ]);
  }

  private mapRow(row: DeviceRow): DeviceRecord {
    return {
      id: row.id,
      secretDigest: row.secret_digest,
      encryptedSigningKey: row.encrypted_signing_key,
      platform: row.platform,
      appVersion: row.app_version,
      isBlocked: row.is_blocked,
      lastSeenAt: new Date(row.last_seen_at),
      createdAt: new Date(row.created_at),
    };
  }
}
