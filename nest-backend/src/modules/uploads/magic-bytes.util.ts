const PDF_MAGIC = Buffer.from('%PDF-', 'ascii');
const PNG_MAGIC = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const JPEG_MAGIC = Buffer.from([0xff, 0xd8, 0xff]);
const ZIP_MAGIC = Buffer.from([0x50, 0x4b, 0x03, 0x04]);
const OLE2_MAGIC = Buffer.from([0xd0, 0xcf, 0x11, 0xe0, 0xa1, 0xb1, 0x1a, 0xe1]);
const RIFF_MAGIC = Buffer.from('RIFF', 'ascii');
const WEBP_MAGIC = Buffer.from('WEBP', 'ascii');
const BMP_MAGIC = Buffer.from('BM', 'ascii');
const TIFF_LE_MAGIC = Buffer.from([0x49, 0x49, 0x2a, 0x00]);
const TIFF_BE_MAGIC = Buffer.from([0x4d, 0x4d, 0x00, 0x2a]);
const FTYP_MAGIC = Buffer.from('ftyp', 'ascii');
const HEIC_BRANDS = new Set(['heic', 'heix', 'hevc', 'hevx', 'mif1', 'msf1']);

export interface MagicByteValidationResult {
  valid: boolean;
  reason?: string;
}

/**
 * Validates binary file signatures (magic bytes) against the claimed file extension.
 * Rejects spoofed extensions, binary executables disguised as text/CSV, and mismatched OOXML archives.
 */
export function validateMagicBytes(buffer: Buffer, extension: string): MagicByteValidationResult {
  const ext = extension.toLowerCase();
  if (buffer.length === 0) {
    return { valid: false, reason: 'File is empty (0 bytes).' };
  }

  switch (ext) {
    case '.pdf':
      return buffer.subarray(0, 5).equals(PDF_MAGIC)
        ? { valid: true }
        : { valid: false, reason: 'Missing %PDF- header.' };

    case '.png':
      return buffer.subarray(0, 8).equals(PNG_MAGIC)
        ? { valid: true }
        : { valid: false, reason: 'Invalid PNG signature.' };

    case '.jpg':
    case '.jpeg':
      return buffer.subarray(0, 3).equals(JPEG_MAGIC)
        ? { valid: true }
        : { valid: false, reason: 'Invalid JPEG signature.' };

    case '.webp':
      return buffer.length >= 12 &&
        buffer.subarray(0, 4).equals(RIFF_MAGIC) &&
        buffer.subarray(8, 12).equals(WEBP_MAGIC)
        ? { valid: true }
        : { valid: false, reason: 'Invalid WebP RIFF/WEBP header.' };

    case '.bmp':
      return buffer.length >= 26 && buffer.subarray(0, 2).equals(BMP_MAGIC)
        ? { valid: true }
        : { valid: false, reason: 'Invalid BMP header.' };

    case '.tif':
    case '.tiff':
      return buffer.length >= 4 &&
        (buffer.subarray(0, 4).equals(TIFF_LE_MAGIC) ||
          buffer.subarray(0, 4).equals(TIFF_BE_MAGIC))
        ? { valid: true }
        : { valid: false, reason: 'Invalid TIFF header.' };

    case '.heic':
    case '.heif': {
      if (buffer.length < 12 || !buffer.subarray(4, 8).equals(FTYP_MAGIC)) {
        return { valid: false, reason: 'Invalid HEIC ISO BMFF ftyp box.' };
      }
      const brand = buffer.subarray(8, 12).toString('ascii');
      return HEIC_BRANDS.has(brand)
        ? { valid: true }
        : { valid: false, reason: `Unsupported HEIC container brand "${brand}".` };
    }

    case '.docx':
    case '.pptx':
    case '.xlsx': {
      if (!buffer.subarray(0, 4).equals(ZIP_MAGIC)) {
        return { valid: false, reason: `Invalid OOXML ZIP signature for ${ext}.` };
      }
      const expectedDir = ext === '.docx' ? 'word/' : ext === '.pptx' ? 'ppt/' : 'xl/';
      return buffer.includes(expectedDir)
        ? { valid: true }
        : { valid: false, reason: `ZIP archive does not contain expected ${expectedDir} structure.` };
    }

    case '.doc':
    case '.ppt':
    case '.xls':
      return buffer.subarray(0, 8).equals(OLE2_MAGIC)
        ? { valid: true }
        : { valid: false, reason: `Invalid legacy Office OLE2 signature for ${ext}.` };

    case '.csv': {
      if (buffer.includes(0x00)) {
        return { valid: false, reason: 'Binary NUL bytes detected in CSV file.' };
      }
      // Reject common binary signatures disguised as CSV
      if (
        buffer.subarray(0, 2).equals(Buffer.from('MZ', 'ascii')) ||
        buffer.subarray(0, 4).equals(Buffer.from('\x7fELF', 'latin1')) ||
        buffer.subarray(0, 5).equals(PDF_MAGIC) ||
        buffer.subarray(0, 4).equals(ZIP_MAGIC)
      ) {
        return { valid: false, reason: 'Executable or binary container disguised as CSV.' };
      }
      return { valid: true };
    }

    default:
      return { valid: false, reason: `No magic-byte rule defined for extension ${ext}.` };
  }
}

/**
 * Strips path components and unsafe characters while preserving extension.
 */
export function sanitizeFilename(rawName: string): string {
  const base = rawName.split(/[/\\]/).pop() ?? 'file';
  const cleaned = base.replace(/[^a-zA-Z0-9._-]/g, '_').replace(/_{2,}/g, '_');
  return cleaned.slice(0, 180) || 'file';
}
