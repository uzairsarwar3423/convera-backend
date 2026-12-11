import { Controller, Get } from '@nestjs/common';
import { DatabaseService } from '../modules/database/database.service.js';

export interface HealthResponse {
  success: true;
  data: {
    status: 'ok' | 'degraded';
    service: string;
    database: 'connected' | 'not_configured' | 'error';
    uptimeSeconds: number;
    timestamp: string;
  };
}

/**
 * Liveness & dependency readiness endpoint.
 */
@Controller('health')
export class HealthController {
  constructor(private readonly databaseService: DatabaseService) {}

  @Get()
  async getHealth(): Promise<HealthResponse> {
    const database = await this.databaseService.checkHealth();
    return {
      success: true,
      data: {
        status: database === 'error' ? 'degraded' : 'ok',
        service: 'convera-nest-backend',
        database,
        uptimeSeconds: Math.floor(process.uptime()),
        timestamp: new Date().toISOString(),
      },
    };
  }
}
