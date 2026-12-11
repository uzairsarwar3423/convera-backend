import { Test, TestingModule } from '@nestjs/testing';
import { DatabaseService } from '../modules/database/database.service.js';
import { HealthController } from './health.controller.js';

describe('HealthController', () => {
  let controller: HealthController;

  beforeEach(async () => {
    const module: TestingModule = await Test.createTestingModule({
      controllers: [HealthController],
      providers: [
        {
          provide: DatabaseService,
          useValue: {
            checkHealth: vi.fn().mockResolvedValue('not_configured'),
          },
        },
      ],
    }).compile();

    controller = module.get<HealthController>(HealthController);
  });

  it('should return healthy status envelope with database status', async () => {
    const res = await controller.getHealth();
    expect(res.success).toBe(true);
    expect(res.data.status).toBe('ok');
    expect(res.data.database).toBe('not_configured');
    expect(res.data.service).toBe('convera-nest-backend');
    expect(typeof res.data.uptimeSeconds).toBe('number');
    expect(Date.parse(res.data.timestamp)).not.toBeNaN();
  });
});
