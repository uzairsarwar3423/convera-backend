import { BadRequestException } from '@nestjs/common';
import { z } from 'zod';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { encryptAesGcm } from '../../common/crypto/aes-gcm.util.js';

const PAGE_RANGE_REGEX = /^\d+(-\d+)?(\s*,\s*\d+(-\d+)?)*$/;

function normalizePageRange(raw: string): string {
  return raw
    .replace(/[\u2012-\u2015\u2212]/g, '-')
    .replace(/\s*-\s*/g, '-')
    .replace(/\s*,\s*/g, ', ')
    .replace(/^[\s,]+|[\s,]+$/g, '');
}

function getPageRangeValidationError(normalized: string): string | null {
  if (!normalized) {
    return 'Enter at least one page number or range (e.g. 1-3, 5).';
  }
  if (!PAGE_RANGE_REGEX.test(normalized)) {
    return 'Use numbers or ranges separated by commas (e.g. 1-3, 5).';
  }
  for (const segment of normalized.split(',')) {
    const part = segment.trim();
    if (part.includes('-')) {
      const [startStr, endStr] = part.split('-');
      const start = Number(startStr);
      const end = Number(endStr);
      if (start < 1 || end < 1) {
        return 'Page numbers must start at 1 or higher.';
      }
      if (start > end) {
        return `Invalid range "${part}": start page cannot exceed end page.`;
      }
    } else if (Number(part) < 1) {
      return 'Page numbers must start at 1 or higher.';
    }
  }
  return null;
}

const requiredPageRangeField = z
  .string()
  .transform(normalizePageRange)
  .superRefine((normalized, ctx) => {
    const err = getPageRangeValidationError(normalized);
    if (err) {
      ctx.addIssue({ code: 'custom', message: err });
    }
  });

const optionalPageRangeField = z
  .string()
  .transform(normalizePageRange)
  .superRefine((normalized, ctx) => {
    if (!normalized) return;
    const err = getPageRangeValidationError(normalized);
    if (err) {
      ctx.addIssue({ code: 'custom', message: err });
    }
  })
  .transform((normalized) => (normalized ? normalized : undefined))
  .optional();

const safeOutputName = z
  .string()
  .trim()
  .min(1)
  .max(120)
  .regex(/^[^/\\:*?"<>|]+$/, 'Output filename contains invalid characters')
  .optional();

const toolOptionSchemas: Record<string, z.ZodTypeAny> = {
  'pdf-to-word': z
    .object({
      ocrMode: z.enum(['auto', 'force', 'off']).default('auto'),
      outputFilename: safeOutputName,
    })
    .strict(),
  'word-to-pdf': z.object({ outputFilename: safeOutputName }).strict(),
  'pdf-to-ppt': z
    .object({
      mode: z.enum(['editable', 'images']).default('editable'),
      outputFilename: safeOutputName,
    })
    .strict(),
  'ppt-to-pdf': z
    .object({
      includeNotes: z.boolean().default(false),
      outputFilename: safeOutputName,
    })
    .strict(),
  'word-to-ppt': z
    .object({
      splitBy: z.enum(['headings', 'sections']).default('headings'),
      theme: z.enum(['light', 'dark']).default('light'),
      outputFilename: safeOutputName,
    })
    .strict(),
  'ppt-to-word': z
    .object({
      includeNotes: z.boolean().default(true),
      includeThumbnails: z.boolean().default(false),
      outputFilename: safeOutputName,
    })
    .strict(),
  'image-to-pdf': z
    .object({
      pageSize: z.enum(['fit', 'a4', 'letter']).default('fit'),
      orientation: z.enum(['auto', 'portrait', 'landscape']).default('auto'),
      margin: z.enum(['none', 'small', 'medium']).default('none'),
      outputFilename: safeOutputName,
    })
    .strict(),
  'pdf-to-image': z
    .object({
      format: z.enum(['png', 'jpg']).default('png'),
      dpi: z.union([z.literal(150), z.literal(300)]).default(150),
      pageRange: optionalPageRangeField,
      outputFilename: safeOutputName,
    })
    .strict(),
  'excel-to-pdf': z
    .object({
      orientation: z.enum(['auto', 'portrait', 'landscape']).default('auto'),
      fitToPage: z.boolean().default(true),
      showGridlines: z.boolean().default(true),
      outputFilename: safeOutputName,
    })
    .strict(),
  'pdf-to-excel': z
    .object({
      structure: z.enum(['per_table', 'single_sheet']).default('per_table'),
      ocrMode: z.enum(['auto', 'force']).default('auto'),
      outputFilename: safeOutputName,
    })
    .strict(),
  'split-pdf': z
    .object({
      mode: z.enum(['range', 'all']).default('range'),
      pageRange: requiredPageRangeField.optional(),
      outputFilename: safeOutputName,
    })
    .strict()
    .refine((val) => val.mode !== 'range' || Boolean(val.pageRange), {
      message: 'pageRange is required when mode is "range"',
    }),
  'merge-pdf': z.object({ outputFilename: safeOutputName }).strict(),
  'compress-pdf': z
    .object({
      preset: z.enum(['low', 'balanced', 'maximum']).default('balanced'),
      outputFilename: safeOutputName,
    })
    .strict(),
  'protect-pdf': z
    .object({
      userPassword: z.string().min(6).max(64),
      ownerPassword: z.string().min(6).max(64).optional(),
      allowPrinting: z.boolean().default(true),
      allowCopying: z.boolean().default(false),
      outputFilename: safeOutputName,
    })
    .strict(),
};

export interface ValidatedJobOptions {
  sanitizedOptions: Record<string, unknown>;
  workerOptions: Record<string, unknown>;
  encryptedSecrets: Record<string, string>;
}

/**
 * Validates per-tool options, removes passwords from DB-persisted sanitizedOptions,
 * and encrypts transient passwords with AES-256-GCM for the BullMQ worker payload.
 */
export function validateAndSanitizeJobOptions(
  toolId: string,
  rawOptions: Record<string, unknown> | undefined,
  jobEncryptionKey: string,
): ValidatedJobOptions {
  const schema = toolOptionSchemas[toolId];
  if (!schema) {
    throw new BadRequestException({
      code: ERROR_CODES.TOOL_NOT_FOUND,
      message: `No option schema registered for tool "${toolId}".`,
    });
  }

  const parsed = schema.safeParse(rawOptions ?? {});
  if (!parsed.success) {
    throw new BadRequestException({
      code: ERROR_CODES.VALIDATION_ERROR,
      message: 'Invalid conversion options.',
      details: parsed.error.issues.map((i) => `${i.path.join('.') || 'options'}: ${i.message}`),
    });
  }

  const validated = { ...(parsed.data as Record<string, unknown>) };

  if (toolId === 'protect-pdf') {
    const userPassword = String(validated.userPassword);
    const ownerPassword =
      typeof validated.ownerPassword === 'string' ? validated.ownerPassword : undefined;

    const encryptedSecrets: Record<string, string> = {
      userPassword: encryptAesGcm(userPassword, jobEncryptionKey),
    };
    if (ownerPassword) {
      encryptedSecrets.ownerPassword = encryptAesGcm(ownerPassword, jobEncryptionKey);
    }

    const sanitizedOptions: Record<string, unknown> = {
      hasUserPassword: true,
      hasOwnerPassword: Boolean(ownerPassword),
      allowPrinting: Boolean(validated.allowPrinting),
      allowCopying: Boolean(validated.allowCopying),
      encryptionAlgorithm: 'AES-256',
      ...(validated.outputFilename ? { outputFilename: validated.outputFilename } : {}),
    };

    const workerOptions: Record<string, unknown> = {
      allowPrinting: Boolean(validated.allowPrinting),
      allowCopying: Boolean(validated.allowCopying),
      ...(validated.outputFilename ? { outputFilename: validated.outputFilename } : {}),
    };

    return { sanitizedOptions, workerOptions, encryptedSecrets };
  }

  return {
    sanitizedOptions: validated,
    workerOptions: validated,
    encryptedSecrets: {},
  };
}
