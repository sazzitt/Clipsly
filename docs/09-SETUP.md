# Environment Setup & Developer Guide

**Project Name:** AI Video Clipper (Working Title: Clipsly)  
**Document Version:** 1.1.0  
**Status:** IMPLEMENTED & VERIFIED (Phase 20)  
**Author:** DevOps & Systems Infrastructure Engineer  
**Host Target Machine:** ASUS TUF A15 Laptop (Tested and Verified)

---

## 1. Verified Local Host Specifications

The development environment has been initialized and verified directly on the target machine:

| Component | Verified Specification | Verification Command | Status |
|---|---|---|---|
| **Operating System** | Windows 11 Build 10.0.26300 (64-bit) | `[System.Environment]::OSVersion` | **VERIFIED** |
| **CPU** | AMD Ryzen 7 7435HS (8 Cores, 16 Logical Processors) | `Get-CimInstance Win32_Processor` | **VERIFIED** |
| **GPU** | NVIDIA GeForce RTX 3050 Laptop GPU (4096 MB VRAM) | `nvidia-smi` | **VERIFIED** |
| **GPU Driver** | NVIDIA Driver 596.49 (CUDA 13.2 support) | `nvidia-smi` | **VERIFIED** |
| **System RAM** | 16.0 GB DDR5 | `(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory` | **VERIFIED** |
| **Available Disk** | SSD C: Drive (75+ GB free) | `Get-PSDrive C` | **VERIFIED** |
| **Python** | Python 3.14.3 (64-bit) | `python --version` | **VERIFIED** |
| **Node.js** | Node.js v24.14.0 | `node --version` | **VERIFIED** |
| **npm** | npm 11.9.0 | `npm --version` | **VERIFIED** |
| **Git** | Git for Windows 2.55.0 | `git --version` | **VERIFIED** |
| **FFmpeg** | FFmpeg 9.0.2-full_build (gyan.dev) | `ffmpeg -version` | **VERIFIED** |
| **NVENC Support** | `h264_nvenc`, `hevc_nvenc`, `av1_nvenc` listed (`runtime_available=False` on Driver 596.49 / NVENC 13.0 vs FFmpeg 9.0.2 needing 13.1; automatic `libx264` CPU fallback) | `ffmpeg -encoders` | **VERIFIED** |
| **libass Support** | Subtitles and ASS filter available | `ffmpeg -filters` | **VERIFIED** |

---

## 2. Directory Layout & Storage Topology

The repository follows a clean monorepo architecture:

```
Clipsly/
├── .venv/                   # Python virtual environment (ignored in git)
├── backend/                 # FastAPI REST API backend
│   ├── alembic/             # Database migration engine (async SQLite)
│   ├── app/
│   │   ├── api/v1/          # Modular API endpoints (system, etc.)
│   │   ├── core/            # Config, database engine, logging
│   │   ├── schemas/         # Pydantic v2 schemas
│   │   ├── services/        # System, media, and AI services
│   │   └── main.py          # FastAPI application & lifespan
│   ├── requirements.txt     # Python backend dependencies
│   └── tests/               # Pytest async test suite
├── frontend/                # React 18 + Vite 6 + TypeScript application
│   ├── src/                 # UI components, API service, styles
│   ├── package.json         # Frontend dependencies (Tailwind, Lucide, Radix)
│   └── vite.config.ts       # Path aliases & /api proxy to 127.0.0.1:8000
├── data/                    # SQLite database directory (clipsly.db in WAL mode)
├── logs/                    # Application log files (clipsly_app.log)
├── storage/                 # Local filesystem media storage
│   ├── uploads/             # Raw user video uploads
│   ├── audio/               # Extracted 16kHz mono audio WAV files
│   ├── transcripts/         # Faster-Whisper raw transcripts
│   ├── clips/               # Rendered short video segments
│   ├── subtitles/           # Generated .ass & .srt subtitle files
│   ├── exports/             # Final 9:16 vertical MP4 output files
│   └── temp/                # Ephemeral slicing & filter buffers
├── scripts/                 # Utility & verification scripts (verify_phase06.py)
└── docs/                    # Complete 15-document technical specification
```

---

## 3. Quick Start & Execution Guide

### Step 1: Clone Repository & Virtual Environment Setup
```powershell
cd Clipsly

# Create virtual environment if not already present
python -m venv .venv

# Activate virtual environment
.\.venv\Scripts\Activate.ps1

# Install backend dependencies (including FastAPI, SQLAlchemy, python-multipart, pytest)
pip install -r backend/requirements.txt

# Ensure FFmpeg/FFprobe is on system PATH (required for media validation)
ffprobe -version

# Apply latest database schema migrations (use -c backend/alembic.ini from repo root)
alembic -c backend/alembic.ini upgrade head
```

### Step 2: Frontend Setup
```powershell
cd frontend
npm install
cd ..
```

### Step 3: Run Verification Checks
```powershell
# Validates database migration state and backend tests
.\.venv\Scripts\alembic.exe -c backend/alembic.ini current
.\.venv\Scripts\pytest.exe -v backend/tests
```

### Step 4: Run Frontend Checks
```powershell
cd frontend
npm run lint
npx vitest run
npm run build
cd ..
```

### Step 5: Launch Backend Development Server
```powershell
# Starts FastAPI server on strict localhost binding
.\.venv\Scripts\uvicorn.exe backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```
- Interactive Swagger UI: `http://127.0.0.1:8000/docs` (enabled when `DEBUG=True`)
- Health Endpoint: `http://127.0.0.1:8000/api/v1/system/health`
- Startup lifespan automatically runs WAL pragmas and interrupted job/export recovery (`reconcile_interrupted_startup_state`, `reconcile_incomplete_exports`).

### Step 6: Launch Frontend Development Server
In a second terminal:
```powershell
cd Clipsly\frontend
npm run dev
```
- Frontend UI: `http://127.0.0.1:5173`
- All requests to `/api/*` are transparently proxied by Vite to `http://127.0.0.1:8000`.
- Press `Ctrl+C` in each terminal to shut down cleanly. Final burned exports are written under `storage/exports/`.

---

## 4. Hardware Safety Boundaries

1. **Localhost Binding:** Backend binds exclusively to `127.0.0.1`. Never expose to `0.0.0.0`.
2. **Sequential Model Lifecycle:** Faster-Whisper transcription and NVENC video encoding must execute sequentially to observe the 4GB VRAM ceiling.
3. **SQLite WAL Mode:** Concurrency is guaranteed via Write-Ahead Logging (`PRAGMA journal_mode=WAL;`) with a 30-second busy timeout.
