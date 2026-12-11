# 06 — Database & Storage Design

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Database Platform & Connection Strategy (Supabase PostgreSQL)

**Supabase PostgreSQL** serves as the persistent relational metadata store for anonymous devices, uploaded/output file metadata, conversion jobs, stage audit events, and cleanup lifecycles.

### Connection Pooling & Plan Constraints (Verified 2026-12-06)
- **Supavisor Transaction Mode (Port `6543`):** Used by all runtime NestJS API queries for high-concurrency short transactions (~200 pooled connections on Micro/Pro tier; scales with compute size). Disable prepared statements in ORM config when using Transaction Mode.
- **Direct / Session Mode (Port `5432`):** Used exclusively for schema migrations (`drizzle-kit` / `prisma migrate`) during CI/CD.
- **Tier Note:** Supabase Free tier auto-pauses after 7 days of inactivity (~60 direct / ~200 pooler connections, 0.5 GB RAM). Production MUST run on **Supabase Pro** or higher to prevent database auto-pause.
- **Security Rule:** Passwords for `Protect PDF`, raw document contents, and Cloudinary signed URLs are **NEVER** stored in PostgreSQL.

---

## 2. Entity Relationship Diagram

```mermaid
erDiagram
    DEVICES ||--o{ FILE_ASSETS : owns
    DEVICES ||--o{ CONVERSION_JOBS : initiates
    CONVERSION_JOBS ||--|{ JOB_INPUT_FILES : consumes
    FILE_ASSETS ||--o{ JOB_INPUT_FILES : referenced_by
    FILE_ASSETS |o--o| CONVERSION_JOBS : produced_by
    CONVERSION_JOBS ||--o{ JOB_STAGE_EVENTS : records

    DEVICES {
        uuid id PK
        text secret_hash
        text platform
        text app_version
        timestamptz last_seen_at
        timestamptz created_at
    }

    FILE_ASSETS {
        uuid id PK
        uuid device_id FK
        text role
        text original_filename
        text sanitized_filename
        text extension
        text mime_type
        bigint size_bytes
        int page_count
        text sha256_checksum
        text cloudinary_public_id
        text cloudinary_resource_type
        text cloudinary_delivery_type
        text storage_status
        timestamptz expires_at
        timestamptz deleted_at
        timestamptz created_at
    }

    CONVERSION_JOBS {
        uuid id PK
        uuid device_id FK
        text tool_id
        text status
        text current_stage
        jsonb sanitized_options
        uuid output_file_id FK
        text output_filename
        text error_code
        text error_message
        int retry_count
        bigint processing_duration_ms
        timestamptz queued_at
        timestamptz started_at
        timestamptz completed_at
        timestamptz expires_at
        timestamptz created_at
    }

    JOB_INPUT_FILES {
        uuid job_id FK
        uuid file_id FK
        int sort_order
    }

    JOB_STAGE_EVENTS {
        bigserial id PK
        uuid job_id FK
        text stage
        text message
        timestamptz occurred_at
    }
```

---

## 3. PostgreSQL Schema Specification

```sql
-- Enable UUID extension if not already enabled in Supabase
CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- 1. Anonymous Device Identities
CREATE TABLE devices (
    id              UUID PRIMARY KEY,                        -- Client-generated UUIDv4
    secret_hash     TEXT NOT NULL,                           -- SHA-256 hex of 256-bit device_secret
    platform        TEXT NOT NULL CHECK (platform IN ('ios', 'android', 'unknown')),
    app_version     TEXT NOT NULL,
    is_blocked      BOOLEAN NOT NULL DEFAULT FALSE,          -- Abuse mitigation switch
    last_seen_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. File Assets (Inputs & Outputs stored privately in Cloudinary)
CREATE TABLE file_assets (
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
CREATE TABLE conversion_jobs (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id               UUID NOT NULL REFERENCES devices(id) ON DELETE CASCADE,
    tool_id                 TEXT NOT NULL,                   -- e.g., 'pdf-to-word', 'merge-pdf'
    status                  TEXT NOT NULL DEFAULT 'queued'
                            CHECK (status IN ('queued', 'processing', 'completed', 'failed', 'cancelled', 'expired')),
    current_stage           TEXT NOT NULL DEFAULT 'queued'
                            CHECK (current_stage IN (
                                'queued', 'preparing', 'processing', 'converting',
                                'compressing', 'finalizing', 'uploading_result',
                                'completed', 'failed', 'cancelled'
                            )),
    sanitized_options       JSONB NOT NULL DEFAULT '{}'::jsonb, -- NEVER contains plaintext passwords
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

-- 4. Ordered Mapping of Input Files per Job (supports Merge PDF & Image to PDF)
CREATE TABLE job_input_files (
    job_id      UUID NOT NULL REFERENCES conversion_jobs(id) ON DELETE CASCADE,
    file_id     UUID NOT NULL REFERENCES file_assets(id) ON DELETE CASCADE,
    sort_order  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (job_id, file_id)
);

-- 5. Stage Transition Audit Trail (Lightweight observability)
CREATE TABLE job_stage_events (
    id           BIGSERIAL PRIMARY KEY,
    job_id       UUID NOT NULL REFERENCES conversion_jobs(id) ON DELETE CASCADE,
    stage        TEXT NOT NULL,
    message      TEXT,
    occurred_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Indexes for High-Frequency Queries
CREATE INDEX idx_jobs_device_created
    ON conversion_jobs (device_id, created_at DESC);

CREATE INDEX idx_jobs_status_expires
    ON conversion_jobs (status, expires_at);

CREATE INDEX idx_assets_cleanup
    ON file_assets (storage_status, expires_at)
    WHERE storage_status IN ('active', 'failed_delete');

CREATE INDEX idx_stage_events_job
    ON job_stage_events (job_id, occurred_at ASC);
```

### Sensitive Options Rule (`sanitized_options`)
When a user runs **Protect PDF**, `sanitized_options` stores only non-secret configuration flags:
```json
{
  "hasUserPassword": true,
  "hasOwnerPassword": false,
  "allowPrinting": true,
  "allowCopying": false,
  "encryptionAlgorithm": "AES-256"
}
```
The actual password is **never** inserted into `conversion_jobs` or `job_stage_events`.

---

## 4. File Storage Architecture (Cloudinary)

### 4.1 Verified Capabilities, Limits & Account Configuration
Based on Cloudinary documentation verified on `2026-12-06`:
1. **Asset Classification (`resource_type: "raw"`):**
   - All user documents (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.csv`, `.png`, `.jpg`, `.zip`) are uploaded explicitly with `resource_type: "raw"` so Cloudinary treats them as opaque binary blobs and **never auto-parses, transforms, or generates public image derivatives** of confidential PDFs.
2. **Delivery Privacy (`type: "authenticated"`):**
   - Files are uploaded with `type: "authenticated"` (or `private`), requiring cryptographic signatures for every download. Direct unauthenticated HTTP requests fail with `401/403`.
3. **Critical Account Setting — PDF Delivery Block:**
   - Cloudinary enables **"Restrict PDF and ZIP files delivery"** by default on many accounts, which rejects even signed PDF/ZIP downloads with `401/403 Blocked for Delivery`.
   - **Mandatory Setup Action:** In Cloudinary Console → *Settings* → *Security*, uncheck/disable *"Allow delivery of PDF and ZIP files"* restriction (keeping asset `type: "authenticated"` so security relies on signed URLs rather than a global block).
4. **Raw File Size Caps by Cloudinary Plan:**
   - **Free Plan:** **10 MB** max per `raw` file.
   - **Plus Plan:** **20 MB** max per `raw` file.
   - **Advanced Plan:** **40 MB** max per `raw` file.
   - **Enterprise Plan:** Custom (> 40 MB).
   - *Implication:* Backend `MAX_FILE_SIZE_BYTES` must never exceed the provisioned Cloudinary plan limit, OR if MVP requires > 40 MB files without Enterprise pricing, raw storage should migrate behind the `StorageService` interface to Cloudflare R2 / AWS S3 / Supabase Storage.

### 4.2 Cloudinary Folder & Naming Convention
```text
theconverted/
└── <env>/                         # dev | staging | prod
    └── <device_id>/
        ├── inputs/
        │   └── <file_uuid>.<ext>  # e.g., 9f3c...a1.pdf
        └── outputs/
            └── <job_uuid>/
                └── <output_uuid>.<ext>
```
- Original user filenames are **never** placed inside Cloudinary `public_id` paths (preventing path traversal, encoding bugs, or leaking sensitive filenames in URLs).
- Download filename preservation is handled at signed URL generation (`attachment` / `Content-Disposition` filename parameter or local download filename returned by `GET /api/v1/jobs/:id/download`).

### 4.3 Upload & Download Strategies

#### Upload Strategy (Backend-Mediated Streaming Validation)
1. Mobile uploads file via `POST /api/v1/uploads` (`multipart/form-data`) to NestJS.
2. NestJS verifies device HMAC, streams file to a temporary bounded buffer/file, checks exact byte size, verifies magic bytes + extension match, computes `SHA-256`, and uploads to Cloudinary (`resource_type: 'raw'`, `type: 'authenticated'`), deleting the NestJS temp file immediately.

#### Download Strategy (Time-Limited Signed URLs)
1. Python worker downloads input via short-lived server-generated signed URL (`TTL = 10 minutes`).
2. Mobile client requests `GET /api/v1/jobs/:id/download`.
3. NestJS verifies `device_id` ownership and `expires_at > NOW()`, generates a Cloudinary `private_download_url` with `expires_at = now + 900s` (15 minutes) and `attachment: true`, and returns `{ downloadUrl, expiresAt, outputFilename, sizeBytes }`.

---

## 5. Retention, Expiration & Automated Cleanup Lifecycle

| Artifact | Server Retention | Behavior After Expiration |
| :--- | :--- | :--- |
| **Input & Output Binaries (Cloudinary)** | **24 Hours** from creation | Deleted permanently via Cloudinary Admin/Upload `destroy` API. |
| **Job Metadata (`conversion_jobs`)** | **30 Days** (History display) | Status transitions to `expired` once binary is deleted; rows > 30 days purged via weekly vacuum/delete job. |
| **Stage Audit Events (`job_stage_events`)** | **7 Days** | Pruned automatically to keep table size compact. |
| **User-Initiated Delete (`DELETE /api/v1/jobs/:id`)** | **Immediate** | Marks job deleted, deletes Cloudinary input (if unshared) & output assets immediately. |

### Cleanup Worker Flow
1. Every **15 minutes**, NestJS `@Cron('*/15 * * * *')` queries up to 100 `file_assets` where `storage_status = 'active' AND expires_at <= NOW()`.
2. Transitions rows to `'deleting'`, calls Cloudinary `api.delete_resources(public_ids, resource_type='raw', type='authenticated')`.
3. On success: updates `storage_status = 'deleted'`, `deleted_at = NOW()`, and updates linked `conversion_jobs.status = 'expired'` (for `completed` jobs whose output expired).
4. On Cloudinary transient failure: marks `'failed_delete'` for retry on the next sweep with alerting if stuck > 2 hours.

---

## 6. Migrations & Backup Strategy

- **Migrations:** Managed in version-controlled SQL migration files (via Drizzle Kit or Prisma Migrate) executed against Supabase direct port `5432` before deploying new NestJS containers. Never modify production schema manually in Supabase Studio.
- **Backups:** Rely on Supabase Pro automated daily backups + Point-in-Time Recovery (PITR) if enabled. Because files are ephemeral (24h TTL) and user documents are never stored in PostgreSQL, database backups contain only non-sensitive metadata and anonymous device keys.
