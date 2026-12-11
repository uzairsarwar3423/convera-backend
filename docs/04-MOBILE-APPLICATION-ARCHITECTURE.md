# 04 — Mobile Application Architecture

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Architecture Overview

The mobile application is built using **React Native + Expo (SDK 58 target)** with **TypeScript**, **Expo Router** for file-based navigation, **TanStack Query** for server state & synchronization, **Zustand** for lightweight client/UI state, and **React Hook Form + Zod** for option form validation.

The architecture follows a **feature-based modular design** layered cleanly into Presentation (screens/components), Application State (stores/hooks), Domain (tool registry/schemas), and Infrastructure (API client, WebSocket client, secure storage, file system).

---

## 2. Recommended Technology Stack & Package Matrix

> **Compatibility Rule:** Always install Expo-managed packages with `npx expo install <pkg>` and verify with `npx expo-doctor` so native versions match the active Expo SDK (verified SDK 58 targets React Native `0.88.1`, React `19.3.0`, Node `>= 22.13.x` as of 2026-12-06).

| Package | Purpose & Responsibility | Notes / Compatibility |
| :--- | :--- | :--- |
| `expo` (~58.x) | Core Expo SDK runtime & build tooling | Managed workflow with prebuild/EAS Build |
| `react-native` (~0.88.x) | Cross-platform native UI framework | Paired strictly with Expo SDK |
| `typescript` (~5.x) | Strict static typing across app & API DTOs | `strict: true` required |
| `expo-router` | File-based navigation, tabs, stacks, deep links | Replaces manual React Navigation setup |
| `@tanstack/react-query` | Server state caching, job polling fallback, mutations | Persisted optional or paired with local history |
| `zustand` | Client state (theme, onboarding, active upload queue, tool prefs) | Persisted via `AsyncStorage` middleware |
| `react-hook-form` + `@hookform/resolvers` | Performant forms for Protect PDF, Split PDF, Image-to-PDF options | Minimal re-renders |
| `zod` | Schema validation for tool options, API responses, env vars | Shared validation contracts |
| `expo-document-picker` | OS file browser for PDF, DOCX, PPTX, XLSX, CSV | Use `copyToCacheDirectory: true` |
| `expo-image-picker` | Multi-image gallery selection & EXIF handling | Used by `Image to PDF` |
| `expo-file-system` | Streaming upload/download, cache size calculation, file cleanup | Handles `FileSystem.uploadAsync` & `createDownloadResumable` |
| `expo-sharing` | Native OS Share Sheet (AirDrop, WhatsApp, Drive, Mail, Files) | Requires local file URI |
| `expo-secure-store` | Keychain (iOS) / Keystore (Android) for `device_id` & `device_secret` | Encrypted hardware-backed storage |
| `expo-crypto` | UUIDv4 & HMAC-SHA256 / SHA-256 request signing | Native crypto primitives |
| `expo-haptics` | Subtle tactile feedback on actions & drag reorder | iOS Taptic / Android vibration |
| `react-native-reanimated` | Smooth 60/120fps layout transitions & drag-reorder animations | Requires Babel plugin |
| `react-native-gesture-handler` | Native gestures for file list drag-to-reorder & bottom sheets | Wraps root layout |
| `react-native-safe-area-context` | Notch, dynamic island, and Android gesture bar insets | Root provider |
| `lucide-react-native` (+ `react-native-svg`) | Uniform `1.5px` stroke minimalist icon system | Monochrome stroke tokens |
| `socket.io-client` | Real-time job stage updates via NestJS Socket.IO Gateway | WebSocket transport + auto-reconnect |
| `@react-native-async-storage/async-storage` | Local history cache, onboarding flag, theme preference | Non-sensitive data only |
| `@gorhom/bottom-sheet` | Native-feeling bottom sheets for confirmations & info | Uses Reanimated + Gesture Handler |

---

## 3. Folder Structure (Feature-Based Architecture)

```text
mobile/
├── app/                              # Expo Router file-based routes
│   ├── _layout.tsx                   # Root providers (QueryClient, Gesture, SafeArea, Theme, Socket)
│   ├── index.tsx                     # Initial redirect (Welcome vs Tabs)
│   ├── welcome.tsx                   # Welcome screen ("Everything You Need. One Place.")
│   ├── (tabs)/
│   │   ├── _layout.tsx               # 4-Tab bottom navigator (Home, Tools, History, Settings)
│   │   ├── home.tsx                  # Home screen
│   │   ├── tools.tsx                 # All 14 tools by category
│   │   ├── history.tsx               # Conversion history
│   │   └── settings.tsx              # Theme, cache, legal, support
│   ├── tools/
│   │   └── [toolId].tsx              # Dynamic Tool Detail & 8-step conversion workflow
│   └── jobs/
│       └── [jobId].tsx               # Job status / result detail (opened from History/Recent)
├── src/
│   ├── components/
│   │   ├── ui/                       # Design system primitives (Button, Card, Input, Badge, Sheet)
│   │   ├── layout/                   # ScreenContainer, Header, EmptyState, ErrorBanner
│   │   └── feedback/                 # StageStepper, SkeletonCard, Toast
│   ├── features/
│   │   ├── tools/
│   │   │   ├── registry.ts           # Canonical metadata for all 14 tools
│   │   │   ├── schemas.ts            # Per-tool Zod option schemas
│   │   │   ├── components/           # ToolCard, FileDropzone, ReorderableFileList, ToolOptionsForm
│   │   │   └── hooks/                # useFilePicker, useConversionSubmission
│   │   ├── jobs/
│   │   │   ├── api.ts                # Job REST endpoints
│   │   │   ├── socket.ts             # Socket.IO subscription hooks
│   │   │   └── hooks/                # useJobProgress (WS + polling fallback), useDownloadResult
│   │   └── history/
│   │       ├── store.ts              # Local persisted history index + usage frequency counters
│   │       └── components/           # HistoryRow, HistoryFilterBar
│   ├── services/
│   │   ├── api-client.ts             # Fetch/Axios wrapper + HMAC request signer
│   │   ├── device-identity.ts        # Anonymous device_id + device_secret lifecycle
│   │   ├── file-manager.ts           # Upload progress, local download dir, cache size & purge
│   │   └── socket-manager.ts         # Singleton Socket.IO client & app-foreground resync
│   ├── theme/
│   │   ├── tokens.ts                 # Exact Light/Dark hex palette, spacing, radius, typography
│   │   └── ThemeProvider.tsx         # System/Light/Dark resolution
│   ├── store/
│   │   └── app.store.ts              # Onboarding flag, theme preference, active job banner
│   └── utils/
│       ├── formatters.ts             # File size, relative date, extension helpers
│       └── validation.ts             # Client-side MIME/extension/size guards
├── assets/
│   ├── fonts/                        # Inter font weights
│   └── images/                       # Minimal monochrome icon/splash assets
├── app.config.ts
├── tsconfig.json
└── package.json
```

---

## 4. State Management Architecture

### Separation of Concerns
1. **Server State (`@tanstack/react-query`):**
   - Tool capability metadata (`GET /api/v1/tools` — cached aggressively with 24h staleTime + bundled fallback).
   - Server job history (`GET /api/v1/jobs`) and individual job status (`GET /api/v1/jobs/:id`).
   - Mutations for upload initiation, job creation, cancellation, and retry.
2. **Client & Persisted UI State (`zustand` + `AsyncStorage`):**
   - `themeMode`: `'system' | 'light' | 'dark'`
   - `hasCompletedOnboarding`: `boolean`
   - `localHistoryMap`: Metadata + local cached file URI for downloaded results (so History works offline and persists file paths cleanly).
   - `toolUsageCounts`: Local frequency map powering **Frequently Used Tools** on Home.
3. **Secure Identity State (`expo-secure-store`):**
   - `device_id` (UUIDv4) & `device_secret` (hex/base64 256-bit key). Never placed in Zustand/AsyncStorage.
4. **Form State (`react-hook-form` + `zod`):**
   - Transient per-tool configuration (e.g., `Protect PDF` password + confirm password, `Split PDF` page ranges, `Image to PDF` orientation/margins). Reset cleanly on unmount or "Convert Another File".

---

## 5. Anonymous Device Identity & Request Signing Flow

```mermaid
sequenceDiagram
    participant App as Mobile App
    participant Secure as expo-secure-store
    participant API as NestJS API

    App->>Secure: Check device_id & device_secret
    alt First Launch (Not Found)
        App->>App: Generate UUIDv4 device_id + 32-byte random device_secret
        App->>Secure: Store device_id & device_secret
        App->>API: POST /api/v1/devices/register { deviceId, secretHash: SHA256(device_secret) }
        API-->>App: 201 Created
    end
    Note over App,API: Every protected API & WS request
    App->>App: ts = Date.now(), sig = HMAC_SHA256(device_secret, METHOD + PATH + ts + bodyHash)
    App->>API: Headers: X-Device-Id, X-Device-Timestamp, X-Device-Signature
```

---

## 6. File Selection, Upload, Processing & Download Pipeline

### 6.1 File Picking & Pre-Upload Validation
- **Single/Multi Documents:** `DocumentPicker.getDocumentAsync({ type: acceptedMimeTypes, multiple: allowMultiple, copyToCacheDirectory: true })`.
- **Images (`Image to PDF`):** Supports both `ImagePicker.launchImageLibraryAsync({ allowsMultipleSelection: true, orderedSelection: true, quality: 1 })` and `DocumentPicker` (for files in iCloud/Google Drive).
- **Client Validation Gate:** Immediately checks file existence, `size > 0`, `size <= maxFileSizeBytes`, and extension/MIME match before enabling the Primary CTA.

### 6.2 Upload Strategy (Streaming with Real Byte Progress)
- Use `FileSystem.createUploadTask(...)` sending `multipart/form-data` directly to `POST /api/v1/uploads` (or chunked upload if payload > 20 MB in future tiers).
- Real upload percentage (`0–100%`) is computed solely from `totalBytesSent / totalBytesExpectedToSend` during the **`Uploading`** stage.
- Once upload finishes, server responds with verified `fileIds[]` and UI transitions to **`Validating`** / **`Queued`**.

### 6.3 Real-Time Updates + Reconnection + Polling Fallback
1. Client joins Socket.IO room for `jobId` upon job creation.
2. **Primary Channel:** Receives `job:stage` (`preparing`, `processing`, `converting`, `compressing`, `finalizing`, `uploading_result`), `job:completed`, or `job:failed`.
3. **Fallback & Background Recovery:**
   - If Socket.IO disconnects or enters `reconnecting` state for > 3 seconds, TanStack Query automatically activates **adaptive HTTP polling** (`GET /api/v1/jobs/:id` every 2.5s) until WebSocket reconnects or job reaches a terminal state.
   - Listen to React Native `AppState` (`background` → `active`): whenever the app returns to foreground during an active job, immediately force-refetch `GET /api/v1/jobs/:id` and rejoin the Socket.IO room.

### 6.4 Download, Local Cache & Native Sharing
- **Download Directory:** `${FileSystem.documentDirectory}the-converted/outputs/<jobId>/<outputFilename>`.
- Call `GET /api/v1/jobs/:id/download` → receive short-lived Cloudinary signed URL → stream locally using `FileSystem.createDownloadResumable(signedUrl, localPath)`.
- **Share:** Call `Sharing.shareAsync(localPath, { mimeType, UTI })`. If the user taps Share before downloading, transparently download to cache first with a brief loading indicator, then invoke the OS Share Sheet.
- **Cache Management (Settings):** Enumerate `${FileSystem.documentDirectory}the-converted/` + `${FileSystem.cacheDirectory}` temporary picker copies to display exact MB used, and delete recursively on "Clear Local Cache" (retaining lightweight metadata in History marked `Local Copy Deleted`).

---

## 7. iOS & Android Platform Considerations

| Area | iOS Considerations | Android Considerations |
| :--- | :--- | :--- |
| **File Picking** | `copyToCacheDirectory: true` copies iCloud Drive / Files items into readable sandbox cache; `HEIC` images must be normalized or supported cleanly. | Android SAF (`content://`) URIs cannot be passed directly to some native APIs without `copyToCacheDirectory: true`. |
| **Saving Downloaded Files** | Use `Sharing.shareAsync` ("Save to Files") or `UTType` metadata so PDFs/DOCX open cleanly in Apple Files / Preview. | Use `StorageAccessFramework` (SAF) optional "Save to Downloads" or `Sharing.shareAsync` without requiring legacy `WRITE_EXTERNAL_STORAGE` permissions on Android 13+. |
| **Background Uploads/Processing** | iOS suspends JS & WebSockets within ~30s of app backgrounding; `AppState` reconciliation ensures seamless state recovery on return. | Foreground network drops on Doze mode handled gracefully by polling resync upon resume. |
| **Keychain Persistence** | `expo-secure-store` survives app uninstall by default on iOS Keychain unless cleared explicitly; check `hasCompletedOnboarding` in AsyncStorage so reinstalled app resets onboarding cleanly. | `expo-secure-store` uses Android Keystore/EncryptedSharedPreferences and wipes cleanly on uninstall. |

---

## 8. TypeScript & Code Quality Standards

- Enable `"strict": true`, `"noUncheckedIndexedAccess": true`, and path aliases (`@/*` → `src/*`).
- Centralize all 14 tool definitions in `src/features/tools/registry.ts` so Home, Tools, Search, and Tool Detail read from one single source of truth.
- Never catch errors silently; map backend error codes (`FILE_TOO_LARGE`, `UNSUPPORTED_FORMAT`, `ENCRYPTED_PDF_INPUT`, `RATE_LIMITED`, `PROCESSING_TIMEOUT`) to clear, actionable UI messages.
