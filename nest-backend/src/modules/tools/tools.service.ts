import { Injectable, NotFoundException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import type { AppEnv } from '../../config/env.validation.js';
import { TOOL_REGISTRY, type ToolCategory, type ToolDefinition } from './tools.registry.js';

@Injectable()
export class ToolsService {
  constructor(private readonly configService: ConfigService<AppEnv, true>) {}

  getCatalog(category?: ToolCategory) {
    const tools = category
      ? TOOL_REGISTRY.filter((tool) => tool.category === category)
      : [...TOOL_REGISTRY];

    return {
      maxFileSizeBytes: this.configService.get('MAX_FILE_SIZE_BYTES', { infer: true }),
      retentionHours: this.configService.get('FILE_RETENTION_HOURS', { infer: true }),
      tools,
    };
  }

  getToolById(toolId: string): ToolDefinition {
    const found = TOOL_REGISTRY.find((tool) => tool.id === toolId);
    if (!found) {
      throw new NotFoundException({
        code: ERROR_CODES.TOOL_NOT_FOUND,
        message: `Tool "${toolId}" does not exist.`,
      });
    }
    return found;
  }
}
