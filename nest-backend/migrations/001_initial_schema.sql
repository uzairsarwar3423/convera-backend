-- Convera Initial PostgreSQL Schema (Supabase Compatible)
-- Execute via direct connection (port 5432) during migrations.

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Anonymous Device Identities
CREATE TABLE IF NOT EXISTS devices (
    id                    UUID PRIMARY KEY,
    secret_digest         TEXT NOT NULL,
    encrypted_signing_key TEXT NOT NULL,
    platform              TEXT NOT NULL CHECK (platform IN ('ios', 'android', 'unknown')),
    app_version           TEXT NOT NULL,
    is_blocked            BOOLEAN NOT NULL DEFAULT FALSE,
    last_seen_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. File Assets (Private Inputs & Outputs in Cloudinary)
CREATE TABLE IF NOT EXISTS file_assets (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id                UUID NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    role                     TEXT NOT NULL CHECK (role IN ('input', 'output')),
    original_filename        TEXT NOT NULL,
    sanitized_filename       TEXT NOT NULL,
    extension                TEXT NOT NULL,
    mime_type                TEXT NOT NULL,
    size_bytes               BIGINT NOT NULL CHECK (size_bytes > 0),
    page_count               INTEGER,
    sha256_checksum          TEXT NOT NULL,
    cloudinary_public_id     TEXT NOT NULL UNIQUE,
    cloudinary_resource_type TEXT NOT NULL DEFAULT 'raw',
    cloudinary_delivery_type TEXT NOT NULL DEFAULT 'authenticated',
    storage_status           TEXT NOT NULL DEFAULT 'active'
                             CHECK (storage_status IN ('active', 'deleting', 'deleted', 'failed_delete')),
    expires_at               TIMESTAMPTZ NOT NULL,
    deleted_at               TIMESTAMPTZ,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. Conversion Jobs
CREATE TABLE IF NOT EXISTS conversion_jobs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id               UUID NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    tool_id                 TEXT NOT NULL,
    status                  TEXT NOT NULL DEFAULT 'queued'
                            CHECK (status IN ('queued', 'processing', 'completed', 'failed', 'cancelled', 'expired')),
    current_stage           TEXT NOT NULL DEFAULT 'queued'
                            CHECK (current_stage IN (
                                'queued', 'preparing', 'processing', 'converting',
                                'compressing', 'finalizing', 'uploading_result',
                                'completed', 'failed', 'cancelled'
                            )),
    sanitized_options       JSONB NOT NULL DEFAULT '{}'::jsonb,
    output_file_id          UUID REFERENCES file_assets(id) ON DELETE SET NULL,
    output_filename         TEXT,
    error_code              TEXT,
    error_message           TEXT,
    retry_count             INTEGER NOT NULL DEFAULT 0,
    processing_duration_ms  BIGINT,
    queued_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at              TIMESTAMPTZ,
    completed_at            TIMESTAMPTZ,
    expires_at              TIMESTAMPTZ NOT NULL,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. Ordered Input Files per Job
CREATE TABLE IF NOT EXISTS job_input_files (
    job_id      UUID NOT NULL REFERENCES conversion_jobs(id) ON DELETE CASCADE,
    file_id     UUID NOT NULL REFERENCES file_assets(id) ON DELETE CASCADE,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (job_id, file_id)
);

-- 5. Stage Audit Events
CREATE TABLE IF NOT EXISTS job_stage_events (
    id           BIGSERIAL PRIMARY KEY,
    job_id       UUID NOT NULL REFERENCES conversion_jobs(id) ON DELETE CASCADE,
    stage        TEXT NOT NULL,
    message      TEXT,
    occurred_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_jobs_device_created
    ON conversion_jobs (device_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_jobs_status_expires
    ON conversion_jobs (status, expires_at);

CREATE INDEX IF NOT EXISTS idx_assets_cleanup
    ON file_assets (storage_status, expires_at)
    WHERE storage_status IN ('active', 'failed_delete');

CREATE INDEX IF NOT EXISTS idx_stage_events_job
    ON job_stage_events (job_id, occurred_at ASC);
