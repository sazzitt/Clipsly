# Clipsly — Local-First AI Video Clipper

Clipsly is a sovereign, local-first multimedia desktop web application engineered to transform long-form video recordings (podcasts, lectures, interviews) into high-engagement, captioned 9:16 vertical short clips.

Operating entirely on local hardware (optimized for ASUS TUF A15 with NVIDIA RTX 3050 4GB VRAM), Clipsly processes media strictly on your machine with zero cloud dependencies, zero subscription fees, and complete data privacy.

---

## Technical Stack

- **Frontend:** React 18, Vite 6, TypeScript 5, Tailwind CSS, shadcn/ui, Lucide Icons
- **Backend:** Python 3.14 / 3.10+, FastAPI, Uvicorn, Pydantic v2
- **Database:** SQLite 3 (WAL mode) via SQLAlchemy 2.0 Async & aiosqlite, Alembic
- **Media Pipeline:** FFmpeg 9+ (`libass`, `h264_nvenc` when supported by the host NVIDIA driver, automatic `libx264` CPU fallback)
- **Speech-to-Text:** Faster-Whisper (CTranslate2, CUDA Float16 or CPU Int8 fallback) with Silero VAD
- **Highlight Engine:** Heuristic 4D Scoring Engine with optional external AI augmentation

---

## Quick Start (Development)

### 1. Prerequisites
- **Windows 11 (64-bit)**
- **Python 3.10+ (64-bit)** (`3.14.3` verified)
- **Node.js 18+ LTS** and **npm** (`Node.js 24.14.0` verified)
- **FFmpeg 6.0+** with `libass` (and `h264_nvenc` if driver matches encoder NVENC API) on system `PATH`
- **NVIDIA GPU** with updated Studio/Game-Ready drivers (optional for CUDA Faster-Whisper acceleration; encoding automatically falls back to `libx264` on CPU if NVENC API mismatches)

### 2. Backend Setup
```powershell
# In repository root (Clipsly/)
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
alembic -c backend/alembic.ini upgrade head
.\.venv\Scripts\uvicorn.exe backend.app.main:app --host 127.0.0.1 --port 8000 --reload
```

### 3. Frontend Setup
```powershell
cd frontend
npm install
npm run dev
```

Press `Ctrl+C` in each terminal to stop the development servers cleanly; generated clips reside under `storage/clips/` and final burned exports under `storage/exports/`.

---

## Documentation Index

The complete 15-file architectural and product documentation suite resides in [`docs/`](docs/):

- [`docs/01-PRD.md`](docs/01-PRD.md) — Product Requirements Document (29 sections + 20-phase roadmap)
- [`docs/02-DESIGN.md`](docs/02-DESIGN.md) — UI/UX Design System & 14 screen wireframes
- [`docs/03-ARCHITECTURE.md`](docs/03-ARCHITECTURE.md) — System Architecture, 4GB VRAM strategy, ADRs
- [`docs/04-DATABASE.md`](docs/04-DATABASE.md) — SQLite Schema, ER diagram, local storage engine
- [`docs/05-API.md`](docs/05-API.md) — 40 REST endpoints, Pydantic schemas, SSE protocol
- [`docs/06-AGENTS.md`](docs/06-AGENTS.md) — 12 processing modules/agents & pipeline workflow
- [`docs/07-README.md`](docs/07-README.md) — Master documentation index
- [`docs/08-PROJECT-IMPLEMENTATION.md`](docs/08-PROJECT-IMPLEMENTATION.md) — Implementation blueprint
- [`docs/09-SETUP.md`](docs/09-SETUP.md) — Developer setup guide
- [`docs/14-TESTING-AND-QA.md`](docs/14-TESTING-AND-QA.md) — Testing strategy & QA plan
- [`docs/15-DEBUGGING.md`](docs/15-DEBUGGING.md) — Troubleshooting playbooks
