import { redactSensitiveData } from './redact.util.js';

describe('redactSensitiveData', () => {
  it('masks sensitive password, signature, and secret fields recursively', () => {
    const input = {
      jobId: 'job-1',
      options: {
        userPassword: 'super-secret-password',
        allowPrinting: true,
      },
      headers: {
        'X-Device-Signature': 'abcdef1234',
        'X-Device-Id': 'uuid-123',
      },
    };

    const output = redactSensitiveData(input) as typeof input;
    expect(output.jobId).toBe('job-1');
    expect(output.options.userPassword).toBe('[REDACTED]');
    expect(output.options.allowPrinting).toBe(true);
    expect(output.headers['X-Device-Signature']).toBe('[REDACTED]');
    expect(output.headers['X-Device-Id']).toBe('uuid-123');
  });
});
