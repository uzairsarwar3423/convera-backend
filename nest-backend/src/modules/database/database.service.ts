import { Injectable, Logger, OnModuleDestroy } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Pool, type PoolClient, type QueryResult, type QueryResultRow } from 'pg';
import type { AppEnv } from '../../config/env.validation.js';

const TRANSIENT_PG_CODES = new Set(['ECONNRESET', 'ETIMEDOUT', 'ENOTFOUND', 'EAI_AGAIN', 'EPIPE', '57P01']);

function isTransientDbError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const e = err as { code?: string; message?: string };
  if (e.code && TRANSIENT_PG_CODES.has(e.code)) return true;
  const msg = String(e.message ?? '').toLowerCase();
  return (
    msg.includes('connection terminated') ||
    msg.includes('timeout exceeded when trying to connect') ||
    msg.includes('getaddrinfo') ||
    msg.includes('econnreset')
  );
}

@Injectable()
export class DatabaseService implements OnModuleDestroy {
  private readonly logger = new Logger(DatabaseService.name);
  private readonly pool: Pool | null = null;

  constructor(private readonly configService: ConfigService<AppEnv, true>) {
    const databaseUrl = this.configService.get('DATABASE_URL', { infer: true });
    if (databaseUrl) {
      const useSsl = this.configService.get('DATABASE_SSL', { infer: true }) === 'true';
      this.pool = new Pool({
        connectionString: databaseUrl,
        max: 15,
        idleTimeoutMillis: 30_000,
        connectionTimeoutMillis: 10_000,
        keepAlive: true,
        keepAliveInitialDelayMillis: 10_000,
        ...(useSsl ? { ssl: { rejectUnauthorized: false } } : {}),
      });
      this.pool.on('error', (err) => {
        this.logger.warn(`Idle PostgreSQL client error: ${err.message}`);
      });
    }
  }

  isConfigured(): boolean {
    return this.pool !== null;
  }

  async query<T extends QueryResultRow = QueryResultRow>(
    text: string,
    params: unknown[] = [],
  ): Promise<QueryResult<T>> {
    if (!this.pool) {
      throw new Error('PostgreSQL pool is not configured (missing DATABASE_URL).');
    }
    try {
      return await this.pool.query<T>(text, params);
    } catch (err) {
      if (isTransientDbError(err)) {
        this.logger.warn(`Retrying transient DB query error: ${(err as Error).message}`);
        await new Promise((r) => setTimeout(r, 150));
        return this.pool.query<T>(text, params);
      }
      throw err;
    }
  }

  async withTransaction<T>(fn: (client: PoolClient) => Promise<T>): Promise<T> {
    if (!this.pool) {
      throw new Error('PostgreSQL pool is not configured (missing DATABASE_URL).');
    }
    const client = await this.pool.connect();
    try {
      await client.query('BEGIN');
      const result = await fn(client);
      await client.query('COMMIT');
      return result;
    } catch (error) {
      await client.query('ROLLBACK');
      throw error;
    } finally {
      client.release();
    }
  }

  async checkHealth(): Promise<'connected' | 'not_configured' | 'error'> {
    if (!this.pool) {
      return 'not_configured';
    }
    try {
      await this.pool.query('SELECT 1');
      return 'connected';
    } catch (err) {
      this.logger.error(`Database health check failed: ${(err as Error).message}`);
      return 'error';
    }
  }

  async onModuleDestroy(): Promise<void> {
    if (this.pool) {
      await this.pool.end();
    }
  }
}
