import { ApiProperty, ApiPropertyOptional } from '@nestjs/swagger';
import { ArrayMaxSize, ArrayMinSize, IsArray, IsObject, IsOptional, IsString, IsUUID } from 'class-validator';

export class CreateJobDto {
  @ApiProperty({ example: 'split-pdf' })
  @IsString()
  toolId: string;

  @ApiProperty({
    type: [String],
    example: ['f1a2b3c4-1111-4222-8333-444455556666'],
  })
  @IsArray()
  @ArrayMinSize(1)
  @ArrayMaxSize(30)
  @IsUUID('4', { each: true })
  inputFileIds: string[];

  @ApiPropertyOptional({
    type: Object,
    example: { mode: 'range', pageRange: '1-3, 5' },
  })
  @IsOptional()
  @IsObject()
  options?: Record<string, unknown>;
}
