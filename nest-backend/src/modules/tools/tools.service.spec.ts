import { NotFoundException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Test } from '@nestjs/testing';
import { TOOL_REGISTRY } from './tools.registry.js';
import { ToolsService } from './tools.service.js';

describe('ToolsService', () => {
  let service: ToolsService;

  beforeEach(async () => {
    const moduleRef = await Test.createTestingModule({
      providers: [
        ToolsService,
        {
          provide: ConfigService,
          useValue: {
            get: vi.fn((key: string) => {
              if (key === 'MAX_FILE_SIZE_BYTES') return 10_485_760;
              if (key === 'FILE_RETENTION_HOURS') return 24;
              return undefined;
            }),
          },
        },
      ],
    }).compile();

    service = moduleRef.get(ToolsService);
  });

  it('contains all 14 canonical initial release tools with unique IDs', () => {
    const catalog = service.getCatalog();
    expect(catalog.tools).toHaveLength(14);
    expect(catalog.maxFileSizeBytes).toBe(10_485_760);
    expect(catalog.retentionHours).toBe(24);
    const ids = new Set(TOOL_REGISTRY.map((t) => t.id));
    expect(ids.size).toBe(14);
  });

  it('filters tools cleanly by category', () => {
    expect(service.getCatalog('document').tools).toHaveLength(6);
    expect(service.getCatalog('image').tools).toHaveLength(2);
    expect(service.getCatalog('spreadsheet').tools).toHaveLength(2);
    expect(service.getCatalog('pdf_management').tools).toHaveLength(4);
  });

  it('throws NotFoundException for unknown tool IDs', () => {
    expect(() => service.getToolById('non-existent')).toThrow(NotFoundException);
  });
});
