import { BadRequestException, Controller, Get, Param, Query, Req } from '@nestjs/common';
import { ApiOperation, ApiParam, ApiQuery, ApiTags } from '@nestjs/swagger';
import type { Request } from 'express';
import { ERROR_CODES } from '../../common/constants/error-codes.js';
import { okResponse } from '../../common/utils/api-response.util.js';
import type { ToolCategory } from './tools.registry.js';
import { ToolsService } from './tools.service.js';

const VALID_CATEGORIES = new Set<ToolCategory>([
  'document',
  'image',
  'spreadsheet',
  'pdf_management',
]);

@ApiTags('Tools')
@Controller('tools')
export class ToolsController {
  constructor(private readonly toolsService: ToolsService) {}

  @Get()
  @ApiOperation({ summary: 'List all 14 supported conversion & PDF tools with limits' })
  @ApiQuery({
    name: 'category',
    required: false,
    enum: ['document', 'image', 'spreadsheet', 'pdf_management'],
  })
  listTools(@Query('category') category?: string, @Req() req?: Request) {
    if (category && !VALID_CATEGORIES.has(category as ToolCategory)) {
      throw new BadRequestException({
        code: ERROR_CODES.VALIDATION_ERROR,
        message: `Invalid category "${category}".`,
      });
    }
    return okResponse(this.toolsService.getCatalog(category as ToolCategory | undefined), req);
  }

  @Get(':toolId')
  @ApiOperation({ summary: 'Get specification and limits for a single tool' })
  @ApiParam({ name: 'toolId', example: 'pdf-to-word' })
  getTool(@Param('toolId') toolId: string, @Req() req?: Request) {
    return okResponse(this.toolsService.getToolById(toolId), req);
  }
}
