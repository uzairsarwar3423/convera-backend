export type DevicePlatform = 'ios' | 'android' | 'unknown';

export interface DeviceRecord {
  id: string;
  secretDigest: string;
  encryptedSigningKey: string;
  platform: DevicePlatform;
  appVersion: string;
  isBlocked: boolean;
  lastSeenAt: Date;
  createdAt: Date;
}

export const DEVICE_REPOSITORY = Symbol('DEVICE_REPOSITORY');

export interface DeviceRepository {
  findById(deviceId: string): Promise<DeviceRecord | null>;
  save(record: DeviceRecord): Promise<DeviceRecord>;
  touchLastSeen(deviceId: string, seenAt: Date): Promise<void>;
}

/**
 * Phase 2 in-memory device store behind the DeviceRepository port.
 * Replaced by Supabase PostgreSQL implementation in Phase 3.
 */
export class InMemoryDeviceRepository implements DeviceRepository {
  private readonly store = new Map<string, DeviceRecord>();

  async findById(deviceId: string): Promise<DeviceRecord | null> {
    return this.store.get(deviceId) ?? null;
  }

  async save(record: DeviceRecord): Promise<DeviceRecord> {
    this.store.set(record.id, { ...record });
    return { ...record };
  }

  async touchLastSeen(deviceId: string, seenAt: Date): Promise<void> {
    const existing = this.store.get(deviceId);
    if (existing) {
      existing.lastSeenAt = seenAt;
    }
  }
}
