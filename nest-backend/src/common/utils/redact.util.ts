const SENSITIVE_KEYS = new Set([
  'password',
  'userpassword',
  'ownerpassword',
  'secrethash',
  'devicesecret',
  'authorization',
  'x-device-signature',
  'cookie',
  'set-cookie',
]);

/**
 * Recursively clones plain objects/arrays and masks sensitive keys before logging.
 */
export function redactSensitiveData(value: unknown, depth = 0): unknown {
  if (depth > 8 || value === null || value === undefined) {
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => redactSensitiveData(item, depth + 1));
  }
  if (typeof value === 'object') {
    const result: Record<string, unknown> = {};
    for (const [key, val] of Object.entries(value as Record<string, unknown>)) {
      if (SENSITIVE_KEYS.has(key.toLowerCase())) {
        result[key] = '[REDACTED]';
      } else {
        result[key] = redactSensitiveData(val, depth + 1);
      }
    }
    return result;
  }
  return value;
}
