# Convera — Backend Workspace

> **"Everything You Need. One Place."**  
> Modular, scalable backend platform powering **Convera** (`D:\Convera\convera-app`) — an all-in-one file conversion and PDF document utility mobile application.

---

## Architecture & Workspace Layout

This workspace contains two independently organized backend applications communicating strictly via Redis (`BullMQ` + Pub/Sub) and private Cloudinary storage:

```text
D:\Convera-backend\
├── nest-backend\                     # NestJS v12 API, HMAC device auth, orchestration, Socket.IO, cleanup
├── python-engine\                    # Independent Python document processing & conversion worker engine
├── infrastructure\                   # Docker Compose & local infrastructure configuration (Redis 7.x)
├── docs\                             # Complete Convera product, architecture, API, DB & conversion docs
├── scripts\                          # Developer utility & environment verification scripts
├── PROJECT-IMPLEMENTATION-STATUS.md  # Live implementation phase & decision tracker
└── BACKEND-IMPLEMENTATION-ROADMAP.md # Dependency-aware backend implementation plan
```

---

## Core Technology Stack

- **API & Orchestration (`nest-backend`):** NestJS + TypeScript, `@nestjs/bullmq`, Socket.IO Gateway, `@nestjs/throttler`, `@nestjs/swagger`
- **Processing Engine (`python-engine`):** Python 3.11+, official `bullmq` worker SDK, `pikepdf`, `pypdfium2`, `pdfplumber`, `python-docx`, `python-pptx`, `openpyxl`, `Pillow`, `img2pdf`, `RapidOCR`, LibreOffice (`unoserver`)
- **Database:** Supabase PostgreSQL (Supavisor Transaction Pooler)
- **Broker & Real-Time Bus:** Redis 7.x (BullMQ queues + Pub/Sub stage events)
- **File Storage:** Cloudinary (`resource_type: "raw"`, `type: "authenticated"`, signed URLs, 24h auto-purge)

---

## Quick Start (Current Phase)

Check [PROJECT-IMPLEMENTATION-STATUS.md](file:///D:/Convera-backend/PROJECT-IMPLEMENTATION-STATUS.md) and [BACKEND-IMPLEMENTATION-ROADMAP.md](file:///D:/Convera-backend/BACKEND-IMPLEMENTATION-ROADMAP.md) for current implementation progress.

### 1. Start Local Redis (Requires Docker Desktop)
```powershell
docker compose -f infrastructure/docker-compose.yml up -d redis
```

### 2. Run NestJS Backend
```powershell
cd nest-backend
copy .env.example .env
npm install
npm run start:dev
```

### 3. Verify Environment
```powershell
.\scripts\verify-env.ps1
```

---

## Documentation Index

- [PROJECT-IMPLEMENTATION-STATUS.md](file:///D:/Convera-backend/PROJECT-IMPLEMENTATION-STATUS.md)
- [BACKEND-IMPLEMENTATION-ROADMAP.md](file:///D:/Convera-backend/BACKEND-IMPLEMENTATION-ROADMAP.md)
- [docs/01-PRODUCT-REQUIREMENTS.md](file:///D:/Convera-backend/docs/01-PRODUCT-REQUIREMENTS.md)
- [docs/02-SOFTWARE-REQUIREMENTS-SPECIFICATION.md](file:///D:/Convera-backend/docs/02-SOFTWARE-REQUIREMENTS-SPECIFICATION.md)
- [docs/05-BACKEND-AND-SYSTEM-ARCHITECTURE.md](file:///D:/Convera-backend/docs/05-BACKEND-AND-SYSTEM-ARCHITECTURE.md)
- [docs/06-DATABASE-AND-STORAGE-DESIGN.md](file:///D:/Convera-backend/docs/06-DATABASE-AND-STORAGE-DESIGN.md)
- [docs/07-FILE-CONVERSION-ENGINE.md](file:///D:/Convera-backend/docs/07-FILE-CONVERSION-ENGINE.md)
- [docs/08-API-AND-REALTIME-SPECIFICATION.md](file:///D:/Convera-backend/docs/08-API-AND-REALTIME-SPECIFICATION.md)
- [docs/09-SECURITY-PRIVACY-AND-DEVOPS.md](file:///D:/Convera-backend/docs/09-SECURITY-PRIVACY-AND-DEVOPS.md)
- [docs/10-TESTING-AND-IMPLEMENTATION-ROADMAP.md](file:///D:/Convera-backend/docs/10-TESTING-AND-IMPLEMENTATION-ROADMAP.md)
- [docs/ARCHITECTURE-DECISIONS.md](file:///D:/Convera-backend/docs/ARCHITECTURE-DECISIONS.md)
- [docs/TOOL-CAPABILITY-MATRIX.md](file:///D:/Convera-backend/docs/TOOL-CAPABILITY-MATRIX.md)
