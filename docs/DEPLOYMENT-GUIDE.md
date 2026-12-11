# Convera Backend — Beginner to Advanced Docker, CI/CD & VPS Deployment Guide

This guide explains how Convera's backend is containerized, how GitHub Actions tests and builds Docker images automatically, what secrets to add in GitHub Settings, and how to deploy & scale on your VPS without colliding with existing ports.

---

## 1. Port & Architecture Map (Zero Port Collision)

| Service | Container Port | Default Host Port | Notes |
| --- | --- | --- | --- |
| **NestJS API (`nest-backend`)** | `3023` | `3023` | HTTP REST + Socket.IO WebSocket (`GET /api/v1/health`) |
| **Python Engine (`worker-fast`)** | `8087` | `127.0.0.1:8087` | Health/readiness probe (`GET /health`) + `convert-fast` queue |
| **Python Office (`worker-office`)** | `8087` | internal only | LibreOffice (`unoserver`) + `convert-office` queue |
| **Python Heavy (`worker-heavy`)** | `8087` | internal only | RapidOCR + PDF-to-DOCX/PPTX + `convert-heavy` queue |
| **Redis (`redis`)** | `6379` | internal only in prod | Isolated inside `convera_prod_net` bridge (never collides on VPS!) |

> Note: In local development (`infrastructure/docker-compose.yml`), Redis binds `127.0.0.1:6379` for convenience; in production (`infrastructure/docker-compose.prod.yml`), Redis has no host port binding at all so another stack on your VPS can keep using host `6379`, `3000`, or `8000` safely.

---

## 2. Step-by-Step: First Push to GitHub (Beginner)

1. **Create an empty GitHub repository** (e.g. `convera-backend`) on github.com. Do **not** initialize with README or license if pushing this existing local repo.
2. **Verify no `.env` secret files are tracked:** `.gitignore` already excludes `.env` and `.env.*` (only `.env.example` / `.env.prod.example` placeholders are committed).
3. Run from `D:\Convera-backend`:
   ```powershell
   git add .
   git commit -m "chore: dockerize backend on ports 3023/8087 with GHCR CI/CD and VPS deploy"
   git branch -M main
   git remote add origin https://github.com/<YOUR_USERNAME>/convera-backend.git
   git push -u origin main
   ```
4. Open the **Actions** tab on GitHub. The workflow `.github/workflows/backend-ci.yml` will automatically:
   - Run **NestJS** TypeScript check (`tsc --noEmit`), linter (`oxlint`), production build (`nest build`), unit tests (`vitest`), and E2E tests (`test:e2e`) with live Redis.
   - Build the **Python Engine** Docker image and run `ruff check` + `pytest` inside the container.
   - Build & push **Docker images** to **GitHub Container Registry (`ghcr.io`)**:
     - `ghcr.io/<your-username>/convera-nest-backend:latest`
     - `ghcr.io/<your-username>/convera-python-engine:latest`

---

## 3. Step-by-Step: VPS Server Preparation (Ubuntu / Debian)

SSH into your VPS (`ssh root@YOUR_VPS_IP`) and run once:

```bash
# 1. Install Docker Engine + Compose plugin
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER

# 2. Create a dedicated deploy folder
sudo mkdir -p /opt/convera-backend
sudo chown -R $USER:$USER /opt/convera-backend

# 3. Create an SSH key pair for GitHub Actions -> VPS (or use your deploy user key)
ssh-keygen -t ed25519 -C "github-actions-convera" -f ~/.ssh/convera_deploy -N ""
cat ~/.ssh/convera_deploy.pub >> ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys

# Print the PRIVATE key to copy into GitHub Secret: VPS_SSH_KEY
cat ~/.ssh/convera_deploy
```

Generate two strong 64-character hex encryption keys on your VPS:

```bash
openssl rand -hex 32   # Use for DEVICE_SECRET_ENCRYPTION_KEY
openssl rand -hex 32   # Use for JOB_PAYLOAD_ENCRYPTION_KEY
```

---

## 4. GitHub Repository Settings -> Secrets (Your `.env` + SSH Setup)

Go to your backend repository on GitHub:
**`Settings` → `Secrets and variables` → `Actions` → `New repository secret`**

Add these secrets so CI/CD pushes your `.env.prod` and deploys automatically on every `git push`:

| Secret Name | Required? | What to Put Inside |
| --- | --- | --- |
| `VPS_HOST` | Yes (for auto-deploy) | Your VPS public IP or hostname (e.g. `203.0.113.10`) |
| `VPS_USER` | Yes (for auto-deploy) | SSH username (e.g. `ubuntu` or `root`) |
| `VPS_SSH_KEY` | Yes (for auto-deploy) | Full private SSH key (`-----BEGIN OPENSSH PRIVATE KEY----- ...`) |
| `VPS_PORT` | Optional (default `22`) | Custom SSH port if not `22` |
| `VPS_DEPLOY_PATH` | Optional (default `/opt/convera-backend`) | Directory on VPS where Compose runs |
| `PROD_ENV_FILE` | **Recommended** (acts as your GitHub-stored `.env`) | Paste the complete contents of `infrastructure/.env.prod.example` filled with your real production Supabase `DATABASE_URL`, `CLOUDINARY_*`, generated 64-hex keys, `CORS_ORIGINS=https://convera.rapto.cloud,http://localhost:8081,http://127.0.0.1:8081`, `NEST_PORT=3023`, `PYTHON_PORT=8087`, and lowercase `GHCR_OWNER` |
| `GHCR_PULL_TOKEN` | Required if repo/packages are private | GitHub Classic PAT with `read:packages` scope so the VPS can pull from `ghcr.io` reliably (or set both GHCR packages to Public in GitHub Package Settings) |

> Security Note: Never store real `.env` files inside Git commits. Storing the production `.env` inside GitHub's encrypted **`PROD_ENV_FILE`** secret keeps passwords out of Git history while letting every CI/CD run deploy updated environment variables cleanly (`chmod 600 .env.prod` on the VPS).

---

## 5. HTTPS Reverse Proxy on VPS (`convera.rapto.cloud` → Port `3023`)

A production-ready Nginx site configuration is committed at `infrastructure/nginx/convera.rapto.cloud.conf`:

```nginx
server {
    listen 80;
    server_name convera.rapto.cloud;

    client_max_body_size 25M;

    location / {
        proxy_pass http://127.0.0.1:3023;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 180s;
        proxy_send_timeout 180s;
    }
}
```

Ensure your domain's DNS `A` record points `convera.rapto.cloud` to your VPS IP, then enable Nginx + free Let's Encrypt TLS on your VPS:

```bash
sudo cp /opt/convera-backend/infrastructure/nginx/convera.rapto.cloud.conf /etc/nginx/sites-available/convera.rapto.cloud
sudo ln -sf /etc/nginx/sites-available/convera.rapto.cloud /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d convera.rapto.cloud
```

Verify HTTPS health externally after Certbot finishes:

```bash
curl -s https://convera.rapto.cloud/api/v1/health
```

> Tip: Set `NEST_BIND_HOST=127.0.0.1` in `PROD_ENV_FILE` / `.env.prod` once Nginx + Certbot are active so port `3023` is only exposed through HTTPS.

---

## 6. Horizontal Scaling & Production Operations (Advanced)

Because worker services in `infrastructure/docker-compose.prod.yml` do not hardcode `container_name`, you can scale conversion capacity horizontally in one command:

```bash
cd /opt/convera-backend

# Scale Office (LibreOffice) & Heavy (OCR/PDF->DOCX) workers based on traffic
docker compose -f infrastructure/docker-compose.prod.yml --env-file .env.prod up -d \
  --scale worker-fast=2 \
  --scale worker-office=3 \
  --scale worker-heavy=2

# Verify live health endpoints locally on VPS
curl -s http://127.0.0.1:3023/api/v1/health
curl -s http://127.0.0.1:8087/health

# Tail logs
docker compose -f infrastructure/docker-compose.prod.yml logs -f --tail=100 nest-backend worker-office
```

---

## 7. Mobile App (`convera-app`) Production URL Wiring

The Expo client (`D:\convera\convera-app`) is already wired to **`https://convera.rapto.cloud`** (`wss://convera.rapto.cloud/jobs` for Socket.IO) across:

- `eas.json` (`preview` and `production` profiles both set `EXPO_PUBLIC_API_BASE_URL=https://convera.rapto.cloud`)
- `.env.production` (automatically loaded on `expo export` / production builds)
- `app.config.ts` and `src/constants/env.ts` (`PRODUCTION_API_ORIGIN = 'https://convera.rapto.cloud'`)

### Common Mobile Build & Testing Commands

```powershell
cd D:\convera\convera-app

# Build installable Android APK pointing to https://convera.rapto.cloud
npx eas build --platform android --profile preview

# Build Play Store App Bundle (AAB) pointing to https://convera.rapto.cloud
npx eas build --platform android --profile production

# Export static production web bundle pointing to https://convera.rapto.cloud
npx expo export --platform web
```

> Local dev note: By default `npx expo start` talks to `http://localhost:3023` (`http://10.0.2.2:3023` on Android emulator). To test local Expo Go directly against your live VPS instead, create `D:\convera\convera-app\.env` containing `EXPO_PUBLIC_API_BASE_URL=https://convera.rapto.cloud` and restart Expo with `npx expo start -c`.
