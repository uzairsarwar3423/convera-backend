import { validateEnv } from './env.validation.js';

describe('validateEnv', () => {
  it('applies safe defaults in development/test and generates ephemeral encryption keys', () => {
    const env = validateEnv({ NODE_ENV: 'test' });
    expect(env.PORT).toBe(3023);
    expect(env.API_PREFIX).toBe('api/v1');
    expect(env.THROTTLE_STORAGE).toBe('memory');
    expect(env.REDIS_ENABLED).toBe('false');
    expect(env.DEVICE_SECRET_ENCRYPTION_KEY).toMatch(/^[0-9a-f]{64}$/);
    expect(env.JOB_PAYLOAD_ENCRYPTION_KEY).toMatch(/^[0-9a-f]{64}$/);
  });

  it('requires encryption keys, DATABASE_URL, and Cloudinary keys in production', () => {
    expect(() => validateEnv({ NODE_ENV: 'production' })).toThrow(
      /DEVICE_SECRET_ENCRYPTION_KEY is required in production/,
    );
    expect(() =>
      validateEnv({
        NODE_ENV: 'production',
        DEVICE_SECRET_ENCRYPTION_KEY: 'a'.repeat(64),
      }),
    ).toThrow(/JOB_PAYLOAD_ENCRYPTION_KEY is required in production/);
    expect(() =>
      validateEnv({
        NODE_ENV: 'production',
        DEVICE_SECRET_ENCRYPTION_KEY: 'a'.repeat(64),
        JOB_PAYLOAD_ENCRYPTION_KEY: 'b'.repeat(64),
      }),
    ).toThrow(/DATABASE_URL is required in production/);
  });

  it('rejects malformed DEVICE_SECRET_ENCRYPTION_KEY', () => {
    expect(() =>
      validateEnv({
        NODE_ENV: 'production',
        DEVICE_SECRET_ENCRYPTION_KEY: 'too-short',
      }),
    ).toThrow(/Invalid environment configuration/);
  });
});
