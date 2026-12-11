# 08 — API & Real-Time Specification

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. API Conventions & Versioning

- **Base URL:** `https://api.theconverted.com/api/v1` *(configurable per environment)*
- **Versioning:** URI path versioning (`/api/v1/`). Breaking schema changes require `/api/v2/`.
- **Content-Type:** `application/json` for all endpoints except file uploads (`multipart/form-data`).
- **Timestamps:** ISO-8601 UTC strings (`2026-12-06T11:45:00.000Z`).
- **OpenAPI / Swagger:** Generated automatically via `@nestjs/swagger` decorators at `/api/docs` (enabled in dev/staging; disabled or IP-restricted in production).

### Anonymous Device Request Authentication (HMAC-SHA256)
Because v1.0 has no user accounts, every endpoint (except `/health` and `/devices/register`) requires signed anonymous device headers:
- `X-Device-Id`: UUIDv4 registered in `devices`
- `X-Device-Timestamp`: Unix epoch milliseconds (rejected if clock skew > ±300 seconds)
- `X-Device-Signature`: `HMAC_SHA256(device_secret, "${METHOD}\n${PATH}\n${TIMESTAMP}\n${SHA256(rawBody)}")`

---

## 2. Standard Response & Error Envelopes

### Success Envelope
```json
{
  "success": true,
  "data": { ... },
  "meta": {
    "requestId": "req_01J...",
    "timestamp": "2026-12-06T11:45:00.000Z"
  }
}
```

### Error Envelope
```json
{
  "success": false,
  "error": {
    "code": "FILE_TOO_LARGE",
    "message": "Uploaded file exceeds the 10 MB limit for the current plan.",
    "statusCode": 413,
    "details": {
      "maxBytes": 10485760,
      "receivedBytes": 14200832
    }
  },
  "meta": {
    "requestId": "req_01J...",
    "timestamp": "2026-12-06T11:45:00.000Z"
  }
}
```

### Canonical Error Codes
`INVALID_SIGNATURE`, `DEVICE_BLOCKED`, `RATE_LIMITED`, `VALIDATION_ERROR`, `FILE_TOO_LARGE`, `UNSUPPORTED_FORMAT`, `CORRUPT_INPUT`, `ENCRYPTED_INPUT_UNSUPPORTED`, `PAGE_LIMIT_EXCEEDED`, `NO_TABLES_DETECTED`, `JOB_NOT_FOUND`, `JOB_FORBIDDEN`, `INPUT_EXPIRED`, `OUTPUT_EXPIRED`, `PROCESSING_TIMEOUT`, `CONVERSION_FAILED`.

---

## 3. REST Endpoint Specifications

### 3.1 Register Anonymous Device
`POST /api/v1/devices/register` (Rate limit: 5/min per IP)

**Request:**
```json
{
  "deviceId": "8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01",
  "secretHash": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
  "platform": "ios",
  "appVersion": "1.0.0"
}
```
**Response (`201 Created`):**
```json
{
  "success": true,
  "data": {
    "deviceId": "8b7d4e21-4c9a-4f2d-9b30-2a19d3f81c01",
    "registeredAt": "2026-12-06T11:40:00.000Z"
  }
}
```

---

### 3.2 Get Tool Metadata & Limits
`GET /api/v1/tools` (Rate limit: 60/min)

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "maxFileSizeBytes": 10485760,
    "retentionHours": 24,
    "tools": [
      {
        "id": "pdf-to-word",
        "name": "PDF to Word",
        "category": "document",
        "acceptedExtensions": [".pdf"],
        "acceptedMimeTypes": ["application/pdf"],
        "outputExtension": ".docx",
        "maxFiles": 1,
        "maxPages": 200,
        "ocrMaxPages": 30,
        "qualityNote": "Complex multi-column layouts may shift slightly during reconstruction."
      },
      {
        "id": "merge-pdf",
        "name": "Merge PDF",
        "category": "pdf_management",
        "acceptedExtensions": [".pdf"],
        "acceptedMimeTypes": ["application/pdf"],
        "outputExtension": ".pdf",
        "minFiles": 2,
        "maxFiles": 20
      }
    ]
  }
}
```

---

### 3.3 Upload File(s)
`POST /api/v1/uploads` (`multipart/form-data`, Rate limit: 20 uploads/min per device)

Form fields: `file` (binary), `toolId` (string, e.g. `"pdf-to-word"`).

**Response (`201 Created`):**
```json
{
  "success": true,
  "data": {
    "fileId": "f1a2b3c4-1111-4222-8333-444455556666",
    "originalFilename": "Q4_Financial_Summary.pdf",
    "extension": ".pdf",
    "mimeType": "application/pdf",
    "sizeBytes": 2451904,
    "pageCount": 14,
    "expiresAt": "2026-12-07T11:41:00.000Z"
  }
}
```

---

### 3.4 Create Conversion Job
`POST /api/v1/jobs` (Supports `Idempotency-Key` header; Rate limit: 15/min, 60/hour per device)

**Request (Example: `split-pdf`):**
```json
{
  "toolId": "split-pdf",
  "inputFileIds": ["f1a2b3c4-1111-4222-8333-444455556666"],
  "options": {
    "mode": "range",
    "pageRange": "1-3, 5",
    "outputFilename": "Q4_Summary_Pages_1-3_5"
  }
}
```
**Request (Example: `protect-pdf` — password never persisted to DB/logs):**
```json
{
  "toolId": "protect-pdf",
  "inputFileIds": ["f1a2b3c4-1111-4222-8333-444455556666"],
  "options": {
    "userPassword": "********",
    "allowPrinting": true,
    "allowCopying": false
  }
}
```
**Response (`202 Accepted`):**
```json
{
  "success": true,
  "data": {
    "jobId": "j9a8b7c6-2222-4333-9444-555566667777",
    "toolId": "split-pdf",
    "status": "queued",
    "currentStage": "queued",
    "queuedAt": "2026-12-06T11:42:00.000Z"
  }
}
```

---

### 3.5 Get Job Status (Also Polling Fallback)
`GET /api/v1/jobs/:jobId` (Rate limit: 120/min per device)

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "jobId": "j9a8b7c6-2222-4333-9444-555566667777",
    "toolId": "compress-pdf",
    "status": "completed",
    "currentStage": "completed",
    "originalFilename": "Lecture_Slides.pdf",
    "inputSizeBytes": 8450120,
    "outputFilename": "Lecture_Slides_compressed.pdf",
    "outputSizeBytes": 2112530,
    "processingDurationMs": 3420,
    "createdAt": "2026-12-06T11:42:00.000Z",
    "completedAt": "2026-12-06T11:42:03.420Z",
    "expiresAt": "2026-12-07T11:42:03.420Z",
    "isExpired": false
  }
}
```

---

### 3.6 List Device History
`GET /api/v1/jobs?limit=20&cursor=<iso_timestamp>&status=completed`

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "items": [
      {
        "jobId": "j9a8b7c6-2222-4333-9444-555566667777",
        "toolId": "compress-pdf",
        "status": "completed",
        "originalFilename": "Lecture_Slides.pdf",
        "outputFilename": "Lecture_Slides_compressed.pdf",
        "outputSizeBytes": 2112530,
        "createdAt": "2026-12-06T11:42:00.000Z",
        "expiresAt": "2026-12-07T11:42:03.420Z",
        "isExpired": false
      }
    ],
    "nextCursor": "2026-12-06T11:42:00.000Z"
  }
}
```

---

### 3.7 Get Signed Download URL
`GET /api/v1/jobs/:jobId/download` (Rate limit: 30/min per device)

**Response (`200 OK`):**
```json
{
  "success": true,
  "data": {
    "downloadUrl": "https://res.cloudinary.com/<cloud>/raw/authenticated/s--...--/v1/theconverted/prod/.../out.pdf",
    "outputFilename": "Lecture_Slides_compressed.pdf",
    "mimeType": "application/pdf",
    "sizeBytes": 2112530,
    "expiresAt": "2026-12-06T11:57:10.000Z"
  }
}
```

---

### 3.8 Cancel, Retry, and Delete Job
- `POST /api/v1/jobs/:jobId/cancel` → Returns `200 OK { "jobId": "...", "status": "cancelled" }` (or `409 Conflict` if already completed).
- `POST /api/v1/jobs/:jobId/retry` → Returns `202 Accepted { "jobId": "...", "status": "queued" }` (or `410 Gone` if input expired, or `400` for `protect-pdf` which requires re-entering password).
- `DELETE /api/v1/jobs/:jobId` → Immediately deletes associated Cloudinary assets and marks job removed from history (`200 OK`).

---

## 4. Real-Time WebSocket Specification (Socket.IO)

### Connection & Authentication
- **Namespace:** `/jobs`
- **Transport:** `['websocket']` (prefer direct WebSocket over HTTP long-polling on mobile).
- **Handshake Auth:** Client passes `{ deviceId, timestamp, signature }` inside Socket.IO `auth` object (`HMAC_SHA256(device_secret, "WS\n/jobs\n${timestamp}")`). Gateway rejects invalid signatures immediately on `handleConnection`.

### Client → Server Events
| Event | Payload | Purpose |
| :--- | :--- | :--- |
| `job:subscribe` | `{ "jobId": "j9a8b7c6-..." }` | Verifies job belongs to `socket.data.deviceId` and joins room `job:<jobId>`. Immediately emits current state snapshot. |
| `job:unsubscribe` | `{ "jobId": "j9a8b7c6-..." }` | Leaves room `job:<jobId>`. |

### Server → Client Events
| Event | Sample Payload | Trigger |
| :--- | :--- | :--- |
| `job:stage` | `{ "jobId": "...", "stage": "converting", "message": "Converting PDF pages to DOCX...", "timestamp": "..." }` | Genuine worker stage transition |
| `job:completed` | `{ "jobId": "...", "stage": "completed", "outputFilename": "Doc.docx", "outputSizeBytes": 482100, "processingDurationMs": 4120, "expiresAt": "..." }` | Result uploaded & verified |
| `job:failed` | `{ "jobId": "...", "stage": "failed", "errorCode": "ENCRYPTED_INPUT_UNSUPPORTED", "errorMessage": "This PDF is password-protected and cannot be converted.", "retryable": false }` | Job failed permanently or cancelled |
| `job:cancelled` | `{ "jobId": "...", "stage": "cancelled", "timestamp": "..." }` | User cancelled job |

### WebSocket Flow & Reconnection Resilience

```mermaid
sequenceDiagram
    participant App as Mobile Socket.IO
    participant GW as NestJS Gateway
    participant Redis as Redis Pub/Sub

    App->>GW: Connect (/jobs, auth: HMAC)
    GW-->>App: Connected
    App->>GW: emit("job:subscribe", { jobId })
    GW-->>App: emit("job:stage", currentSnapshot)
    Redis-->>GW: stage="converting"
    GW-->>App: emit("job:stage", { stage: "converting" })
    Note over App,GW: Network drop / App backgrounded
    App--xGW: Disconnected
    Note over App: Fallback polling activates (2.5s)
    App->>GW: Auto-reconnect + AppState active
    App->>GW: emit("job:subscribe", { jobId })
    GW-->>App: emit("job:completed", finalSnapshot)
```
