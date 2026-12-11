import { BadRequestException } from '@nestjs/common';
import { randomBytes } from 'node:crypto';
import { decryptAesGcm } from '../../common/crypto/aes-gcm.util.js';
import { validateAndSanitizeJobOptions } from './job-options.validator.js';

describe('job-options.validator', () => {
  const hexKey = randomBytes(32).toString('hex');

  it('encrypts protect-pdf passwords and strips plaintext from sanitizedOptions', () => {
    const res = validateAndSanitizeJobOptions(
      'protect-pdf',
      {
        userPassword: 'TopSecretPassword!',
        allowPrinting: false,
        allowCopying: false,
      },
      hexKey,
    );

    expect(res.sanitizedOptions).toEqual({
      hasUserPassword: true,
      hasOwnerPassword: false,
      allowPrinting: false,
      allowCopying: false,
      encryptionAlgorithm: 'AES-256',
    });
    expect(JSON.stringify(res.sanitizedOptions)).not.toContain('TopSecretPassword!');
    expect(JSON.stringify(res.workerOptions)).not.toContain('TopSecretPassword!');
    expect(decryptAesGcm(res.encryptedSecrets.userPassword, hexKey)).toBe('TopSecretPassword!');
  });

  it('requires valid pageRange when split-pdf mode is range and normalizes flexible inputs', () => {
    expect(() =>
      validateAndSanitizeJobOptions('split-pdf', { mode: 'range' }, hexKey),
    ).toThrow(BadRequestException);

    expect(() =>
      validateAndSanitizeJobOptions('split-pdf', { pageRange: '5-2' }, hexKey),
    ).toThrow(BadRequestException);

    const ok = validateAndSanitizeJobOptions(
      'split-pdf',
      { mode: 'range', pageRange: '1-3, 5' },
      hexKey,
    );
    expect(ok.sanitizedOptions.pageRange).toBe('1-3, 5');

    const normalized = validateAndSanitizeJobOptions(
      'split-pdf',
      { pageRange: ' 1 \u2013 3 , 5 , ' },
      hexKey,
    );
    expect(normalized.sanitizedOptions).toEqual({ mode: 'range', pageRange: '1-3, 5' });
  });
});
