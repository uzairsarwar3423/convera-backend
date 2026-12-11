import { sanitizeFilename, validateMagicBytes } from './magic-bytes.util.js';

describe('magic-bytes.util', () => {
  it('accepts valid PDF, PNG, JPEG, WebP, HEIC, OLE2, OOXML, and CSV payloads', () => {
    expect(validateMagicBytes(Buffer.from('%PDF-1.7\n...'), '.pdf').valid).toBe(true);
    expect(
      validateMagicBytes(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x00]), '.png')
        .valid,
    ).toBe(true);
    expect(validateMagicBytes(Buffer.from([0xff, 0xd8, 0xff, 0xe0]), '.jpg').valid).toBe(true);
    expect(validateMagicBytes(Buffer.from('RIFF\x00\x00\x00\x00WEBP'), '.webp').valid).toBe(true);
    expect(validateMagicBytes(Buffer.from('\x00\x00\x00\x18ftypheic'), '.heic').valid).toBe(true);
    expect(
      validateMagicBytes(Buffer.from([0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1]), '.doc')
        .valid,
    ).toBe(true);
    expect(
      validateMagicBytes(Buffer.concat([Buffer.from([0x50, 0x4b, 0x03, 0x04]), Buffer.from('word/document.xml')]), '.docx')
        .valid,
    ).toBe(true);
    expect(validateMagicBytes(Buffer.from('name,amount\nAlice,100\n'), '.csv').valid).toBe(true);
  });

  it('rejects spoofed executables, mismatched OOXML archives, and empty files', () => {
    const mzExe = Buffer.from('MZ\x90\x00\x03\x00\x00\x00');
    expect(validateMagicBytes(mzExe, '.pdf').valid).toBe(false);
    expect(validateMagicBytes(mzExe, '.csv').valid).toBe(false);

    const xlsxRenamedToDocx = Buffer.concat([
      Buffer.from([0x50, 0x4b, 0x03, 0x04]),
      Buffer.from('xl/workbook.xml'),
    ]);
    expect(validateMagicBytes(xlsxRenamedToDocx, '.docx').valid).toBe(false);
    expect(validateMagicBytes(Buffer.alloc(0), '.pdf').valid).toBe(false);
  });

  it('sanitizes path traversal and unsafe characters in filenames', () => {
    expect(sanitizeFilename('../../etc/passwd?bad name.pdf')).toBe('passwd_bad_name.pdf');
    expect(sanitizeFilename('C:\\Users\\Alice\\Report (Final).docx')).toBe('Report_Final_.docx');
  });
});
