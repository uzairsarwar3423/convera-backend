import { randomBytes } from 'node:crypto';
import { z } from 'zod';

const hex64 = z
  .string()
  .regex(/^[0-9a-fA-F]{64}$/, 'Must be a 64-character hex string (32 bytes)');

const envSchema = z.object({
  NODE_ENV: z.enum(['development', 'test', 'production']).default('development'),
  PORT: z.coerce.number().int().min(1).max(65535).default(3023),
  API_PREFIX: z.string().min(1).default('api/v1'),
  CORS_ORIGINS: z.string().default('http://localhost:8081'),
  THROTTLE_STORAGE: z.enum(['memory', 'redis']).default('memory'),
  REDIS_ENABLED: z.enum(['true', 'false']).optional(),
  REDIS_URL: z.string().default('redis://localhost:6379'),
  MAX_FILE_SIZE_BYTES: z.coerce
    .number()
    .int()
    .positive()
    .default(10 * 1024 * 1024),
  FILE_RETENTION_HOURS: z.coerce.number().int().min(1).max(168).default(24),
  SIGNED_DOWNLOAD_TTL_SECONDS: z.coerce.number().int().min(60).max(900).default(900),
  DEVICE_HMAC_WINDOW_SECONDS: z.coerce.number().int().min(30).max(600).default(300),
  DEVICE_SECRET_ENCRYPTION_KEY: hex64.optional(),
  JOB_PAYLOAD_ENCRYPTION_KEY: hex64.optional(),
  DATABASE_URL: z.string().min(1).optional(),
  DATABASE_SSL: z.enum(['true', 'false']).default('true'),
  CLOUDINARY_CLOUD_NAME: z.string().min(1).optional(),
  CLOUDINARY_API_KEY: z.string().min(1).optional(),
  CLOUDINARY_API_SECRET: z.string().min(1).optional(),
  CLOUDINARY_ROOT_FOLDER: z.string().min(1).default('convera/dev'),
});

export type AppEnv = Omit<
  z.infer<typeof envSchema>,
  'DEVICE_SECRET_ENCRYPTION_KEY' | 'JOB_PAYLOAD_ENCRYPTION_KEY' | 'REDIS_ENABLED'
> & {
  DEVICE_SECRET_ENCRYPTION_KEY: string;
  JOB_PAYLOAD_ENCRYPTION_KEY: string;
  REDIS_ENABLED: 'true' | 'false';
};

let ephemeralDeviceKey: string | undefined;
let ephemeralJobKey: string | undefined;

/**
 * Validates process environment variables at application boot.
 * Fails fast in production if required cryptographic, database, or storage credentials are missing.
 */
export function validateEnv(rawEnv: Record<string, unknown>): AppEnv {
  const parsed = envSchema.safeParse(rawEnv);
  if (!parsed.success) {
    const details = parsed.error.issues
      .map((issue) => `${issue.path.join('.')}: ${issue.message}`)
      .join('; ');
    throw new Error(`Invalid environment configuration: ${details}`);
  }

  const data = parsed.data;
  if (data.NODE_ENV === 'production') {
    const requiredInProd = [
      'DEVICE_SECRET_ENCRYPTION_KEY',
      'JOB_PAYLOAD_ENCRYPTION_KEY',
      'DATABASE_URL',
      'CLOUDINARY_CLOUD_NAME',
      'CLOUDINARY_API_KEY',
      'CLOUDINARY_API_SECRET',
    ] as const;

    for (const key of requiredInProd) {
      if (!data[key]) {
        throw new Error(`Invalid environment configuration: ${key} is required in production`);
      }
    }
  }

  if (!data.DEVICE_SECRET_ENCRYPTION_KEY) {
    ephemeralDeviceKey ??= randomBytes(32).toString('hex');
  }
  if (!data.JOB_PAYLOAD_ENCRYPTION_KEY) {
    ephemeralJobKey ??= randomBytes(32).toString('hex');
  }

  const redisEnabled =
    data.REDIS_ENABLED ?? (data.NODE_ENV === 'test' ? 'false' : 'true');

  return {
    ...data,
    REDIS_ENABLED: redisEnabled,
    DEVICE_SECRET_ENCRYPTION_KEY:
      data.DEVICE_SECRET_ENCRYPTION_KEY ?? (ephemeralDeviceKey as string),
    JOB_PAYLOAD_ENCRYPTION_KEY:
      data.JOB_PAYLOAD_ENCRYPTION_KEY ?? (ephemeralJobKey as string),
  };
}
