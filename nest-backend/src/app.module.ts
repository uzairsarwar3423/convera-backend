import { Module } from '@nestjs/common';
import { ConfigModule, ConfigService } from '@nestjs/config';
import { APP_FILTER, APP_GUARD, APP_INTERCEPTOR } from '@nestjs/core';
import { ScheduleModule } from '@nestjs/schedule';
import { ThrottlerModule, ThrottlerStorageService } from '@nestjs/throttler';
import { AppController } from './app.controller.js';
import { AppService } from './app.service.js';
import { AllExceptionsFilter } from './common/filters/all-exceptions.filter.js';
import { RequestContextInterceptor } from './common/interceptors/request-context.interceptor.js';
import { DeviceAwareThrottlerGuard } from './common/throttler/device-throttler.guard.js';
import { RedisThrottlerStorage } from './common/throttler/redis-throttler.storage.js';
import { validateEnv, type AppEnv } from './config/env.validation.js';
import { HealthModule } from './health/health.module.js';
import { CleanupModule } from './modules/cleanup/cleanup.module.js';
import { DatabaseModule } from './modules/database/database.module.js';
import { DevicesModule } from './modules/devices/devices.module.js';
import { JobsModule } from './modules/jobs/jobs.module.js';
import { RealtimeModule } from './modules/realtime/realtime.module.js';
import { StorageModule } from './modules/storage/storage.module.js';
import { ToolsModule } from './modules/tools/tools.module.js';
import { UploadsModule } from './modules/uploads/uploads.module.js';

@Module({
  imports: [
    ConfigModule.forRoot({
      isGlobal: true,
      ignoreEnvFile: process.env.NODE_ENV === 'test',
      validate: validateEnv,
    }),
    ScheduleModule.forRoot(),
    ThrottlerModule.forRootAsync({
      inject: [ConfigService],
      useFactory: (config: ConfigService<AppEnv, true>) => {
        const storageMode = config.get('THROTTLE_STORAGE', { infer: true });
        const redisUrl = config.get('REDIS_URL', { infer: true });

        return {
          throttlers: [
            {
              name: 'short',
              ttl: 60_000,
              limit: 60,
            },
            {
              name: 'hourly',
              ttl: 3_600_000,
              limit: 600,
            },
          ],
          storage:
            storageMode === 'redis'
              ? new RedisThrottlerStorage(redisUrl)
              : new ThrottlerStorageService(),
        };
      },
    }),
    DatabaseModule,
    StorageModule,
    HealthModule,
    ToolsModule,
    DevicesModule,
    UploadsModule,
    JobsModule,
    RealtimeModule,
    CleanupModule,
  ],
  controllers: [AppController],
  providers: [
    AppService,
    {
      provide: APP_FILTER,
      useClass: AllExceptionsFilter,
    },
    {
      provide: APP_INTERCEPTOR,
      useClass: RequestContextInterceptor,
    },
    {
      provide: APP_GUARD,
      useClass: DeviceAwareThrottlerGuard,
    },
  ],
})
export class AppModule {}
