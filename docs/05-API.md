# FastAPI REST API Specification & Contracts

**Project Name:** AI Video Clipper (Working Title: Clipsly)  
**Document Version:** 1.0.0  
**Status:** APPROVED & FINALIZED (Phase 04 Specification Baseline)  
**Author:** Senior Backend Architect & REST API Designer  
**API Prefix:** `/api/v1`  
**Host Binding:** `127.0.0.1:8000` (Localhost loopback only)  

---

## 1. Executive Summary & Design Standards

This document establishes the definitive REST API contracts, Pydantic v2 schemas, endpoint catalog, Server-Sent Events (SSE) protocol, and error envelopes governing all communication between the React frontend and the FastAPI backend.

### 1.1 Architectural Standards
- **RESTful Resource Model:** Nouns in plural kebab-case (`/api/v1/videos`, `/api/v1/processing-jobs`, `/api/v1/clips`).
- **HTTP Methods:**
  - `GET`: Safe, idempotent retrieval. Supports HTTP 206 Partial Content for media streaming.
  - `POST`: Creation of entities and dispatching of background jobs.
  - `PATCH`: Partial updates to entities (e.g., trim timestamps, subtitle styling).
  - `DELETE`: Idempotent removal of entities.
- **Strict Typing:** All request bodies and response payloads are strictly validated using Pydantic v2 models.
- **Localhost Loopback Only:** Server binds exclusively to `127.0.0.1:8000`. External network interfaces are rejected.
- **Standardized Timecodes:** All media offsets are represented as non-negative integer milliseconds (`INTEGER start_ms`, `INTEGER end_ms`).

---

## 2. Standard Request & Response Envelopes

### 2.1 Standard Paginated Response Envelope
For listing endpoints (`GET /api/v1/videos`, `GET /api/v1/exports`), results follow this envelope:

```json
{
  "items": [],
  "total": 42,
  "limit": 20,
  "offset": 0
}
```

### 2.2 Standard Error Response Envelope
Every non-2xx HTTP response adheres strictly to this format:

```json
{
  "error": {
    "code": "RESOURCE_NOT_FOUND",
    "message": "Video with id 'a1b2c3d4-e5f6-7890-abcd-ef1234567890' was not found.",
    "details": null
  }
}
```

#### Standard Error Code Catalog:
- `VALIDATION_ERROR` (422): Input payload failed Pydantic schema validation.
- `RESOURCE_NOT_FOUND` (404): Target database record does not exist.
- `INVALID_FILE_FORMAT` (400): Uploaded container is not supported or corrupted.
- `INSUFFICIENT_STORAGE` (507): Free SSD space is below safety threshold ($< 10\text{ GB}$).
- `JOB_ALREADY_RUNNING` (409): Another heavy GPU pipeline task is active (ADR-002).
- `PROCESS_TIMEOUT` (504): Background FFmpeg subprocess exceeded 10-minute watchdog.
- `CUDA_OUT_OF_MEMORY` (503): GPU memory exhausted; automatic fallback triggered.

---

## 3. Complete Endpoint Catalog (40 Endpoints)

```
┌────────────────────────────────────────────────────────────────────────┐
│                        Catalog by Module                               │
├──────────────────────────────┬─────────────┬───────────────────────────┤
│ Module                       │ Count       │ Routes                    │
├──────────────────────────────┼─────────────┼───────────────────────────┤
│ A. Application & System      │ 5 Endpoints │ `/system/*`               │
│ B. Videos & Media Streaming  │ 5 Endpoints │ `/videos/*`               │
│ C. Processing Jobs & Queue   │ 6 Endpoints │ `/jobs/*`, `/system/events│
│ D. Speech Transcription      │ 4 Endpoints │ `/transcripts/*`          │
│ E. Highlight Detection       │ 4 Endpoints │ `/highlights/*`           │
│ F. Interactive Clips & Studio│ 6 Endpoints │ `/clips/*`                │
│ G. Export & NVENC Rendering  │ 6 Endpoints │ `/exports/*`              │
│ H. Storage & Maintenance     │ 4 Endpoints │ `/storage/*`              │
├──────────────────────────────┼─────────────┼───────────────────────────┤
│ Total Endpoints Documented   │ 40          │ All `/api/v1` routes      │
└──────────────────────────────┴─────────────┴───────────────────────────┘
```

---

## 4. Module A: Application & System Endpoints

### 4.1 `GET /api/v1/system/health`
- **Purpose:** Verifies backend availability, database connection, CUDA availability, and runtime NVENC vs. CPU encoder compatibility.
- **Request Parameters:** None.
- **Response Status:** `200 OK`.
- **Response Schema (`SystemHealthResponse`):**
  ```json
  {
    "status": "healthy",
    "version": "1.0.0",
    "database_connected": true,
    "cuda_available": true,
    "nvenc_available": false,
    "nvenc_encoder_present": true,
    "nvenc_runtime_available": false,
    "selected_video_encoder": "libx264",
    "nvenc_fallback_reason": "Driver does not support the required nvenc API version.",
    "active_jobs_count": 0,
    "uptime_seconds": 1420.5
  }
  ```

### 4.2 `GET /api/v1/system/info`
- **Purpose:** Returns host hardware specs and platform configurations.
- **Response Status:** `200 OK`.
- **Response Schema (`SystemInfoResponse`):**
  ```json
  {
    "os": "Windows 11",
    "cpu": "AMD Ryzen 7 7000 Series (16 Threads)",
    "gpu": "NVIDIA GeForce RTX 3050 Laptop GPU",
    "vram_total_mb": 4096,
    "python_version": "3.11.8",
    "ffmpeg_version": "7.0-full_build"
  }
  ```

### 4.3 `GET /api/v1/system/hardware`
- **Purpose:** Real-time hardware telemetry plus FFmpeg encoder presence vs. verified runtime NVENC initialization status (`libx264` CPU fallback when runtime init fails).
- **Response Status:** `200 OK`.
- **Response Schema (`SystemHardwareTelemetry`):**
  ```json
  {
    "gpu_vram_used_mb": 940,
    "gpu_vram_total_mb": 4096,
    "gpu_vram_free_mb": 3156,
    "gpu_utilization_percent": 12.0,
    "cpu_load_percent": 18.5,
    "system_ram_used_gb": 7.2,
    "system_ram_total_gb": 16.0,
    "ssd_free_space_gb": 128.4,
    "nvenc_encoder_present": true,
    "nvenc_runtime_available": false,
    "selected_video_encoder": "libx264",
    "nvenc_fallback_reason": "Driver does not support the required nvenc API version."
  }
  ```

### 4.4 `GET /api/v1/system/settings`
- **Purpose:** Retrieves all user preferences from `application_settings`.
- **Response Status:** `200 OK`.
- **Response Schema (`SettingsListResponse`):**
  ```json
  {
    "settings": {
      "transcription.default_model": "small",
      "transcription.compute_type": "float16",
      "highlight.min_duration_s": 30,
      "highlight.max_duration_s": 60,
      "highlight.external_api_key": "sk-...masked",
      "export.default_encoder": "h264_nvenc",
      "export.nvenc_preset": "p4",
      "storage.min_free_space_gb": 10,
      "storage.retain_intermediate_clips": false
    }
  }
  ```

### 4.5 `PATCH /api/v1/system/settings`
- **Purpose:** Updates one or more key-value configuration settings.
- **Request Body (`SettingsUpdateRequest`):**
  ```json
  {
    "settings": {
      "transcription.default_model": "base",
      "highlight.external_api_key": "AIzaSyD-new-key"
    }
  }
  ```
- **Response Status:** `200 OK`.

### 4.6 `GET /api/v1/system/dashboard`
- **Purpose:** Consolidated workstation dashboard telemetry aggregating real entity counts, storage diagnostics, hardware telemetry, recent 5 videos, and recent 5 background jobs in a single roundtrip.
- **Request Parameters:** None.
- **Response Status:** `200 OK`.
- **Response Schema (`DashboardSummaryResponse`):**
  ```json
  {
    "counts": {
      "total_videos": 3,
      "total_clips": 8,
      "active_jobs": 1,
      "completed_exports": 5,
      "total_transcripts": 3,
      "total_highlights": 12
    },
    "storage": {
      "ssd_free_gb": 215.4,
      "ssd_total_gb": 512.0,
      "clipsly_storage_bytes": 145000000,
      "storage_path": "C:\\Clipsly\\data\\videos",
      "is_critical": false
    },
    "hardware": {
      "gpu_vram_used_mb": 1850,
      "gpu_vram_total_mb": 4096,
      "gpu_vram_free_mb": 2246,
      "gpu_utilization_percent": 42,
      "cpu_load_percent": 34,
      "system_ram_used_gb": 8.5,
      "system_ram_total_gb": 16.0,
      "ssd_free_space_gb": 215.4
    },
    "system": {
      "status": "healthy",
      "version": "1.0.0",
      "database_connected": true,
      "cuda_available": true,
      "nvenc_available": true,
      "active_jobs_count": 1,
      "uptime_seconds": 420.5
    },
    "recent_videos": [
      {
        "id": "vid-1",
        "filename": "podcast_ep12.mp4",
        "original_filename": "Tech Podcast Episode 12.mp4",
        "file_size_bytes": 84000000,
        "duration_seconds": 1245.0,
        "width": 1920,
        "height": 1080,
        "fps": 30.0,
        "status": "ready",
        "created_at": "2026-11-22T10:00:00Z"
      }
    ],
    "recent_jobs": [
      {
        "id": "job-101",
        "video_id": "vid-2",
        "job_type": "WHISPER_TRANSCRIPTION",
        "status": "PROCESSING",
        "progress_percent": 65,
        "current_step": "Transcribing audio chunks...",
        "error_message": null,
        "created_at": "2026-11-22T11:32:00Z",
        "updated_at": "2026-11-22T11:32:45Z"
      }
    ]
  }
  ```

---

## 5. Module B: Videos & Media Streaming

### 5.1 `POST /api/v1/videos/upload`
- **Purpose:** Ingests a local video file via chunked multipart stream into local SSD storage with FFprobe validation.
- **Request Format:** `multipart/form-data`.
- **Form Fields:** `file: UploadFile` (Binary stream).
- **Validation Rules:**
  - Allowed extensions: `.mp4`, `.mkv`, `.mov`, `.webm` (case-insensitive).
  - Maximum file size: 10 GB (enforced during streaming in 1MB chunks).
  - Minimum duration: 5 minutes ($300\text{s}$); Maximum duration: 120 minutes ($7200\text{s}$).
  - Disk free space must be $\ge 10\text{ GB}$ checked via `shutil.disk_usage`.
  - Must contain both a readable video stream and an audio stream verified by an asynchronous `ffprobe` subprocess (audio track presence; actual speech transcription occurs in Phase 13/14).
  - Zero-byte files and corrupt containers are rejected.
- **Response Status:** `201 Created`.
- **Response Schema (`VideoUploadResponse`):**
  *(Internal filesystem paths are strictly withheld from responses to preserve host filesystem privacy; a safe storage label is returned instead.)*
  ```json
  {
    "id": "e4b2d188-7f3c-4a3a-96e7-8b0108ec73d4",
    "filename": "e4b2d188-7f3c-4a3a-96e7-8b0108ec73d4.mp4",
    "original_filename": "Tech_Interview_Episode_12.mp4",
    "file_size_bytes": 1048576000,
    "duration_seconds": 1824.5,
    "width": 1920,
    "height": 1080,
    "aspect_ratio": "16:9",
    "fps": 30.0,
    "video_codec": "h264",
    "audio_codec": "aac",
    "audio_sample_rate": 48000,
    "audio_channels": 2,
    "status": "READY",
    "created_at": "2026-11-22T13:40:00Z",
    "storage_label": "Local SSD Storage"
  }
  ```
- **Errors:**
  - `400 Bad Request` (`INVALID_FILE_FORMAT`): Unsupported extension, empty file, corrupt container, missing video stream, missing audio stream, duration out of bounds.
  - `413 Payload Too Large` (`FILE_TOO_LARGE`): File size exceeds 10 GB limit.
  - `422 Unprocessable Content` (`VALIDATION_ERROR`): Missing file multipart field.
  - `507 Insufficient Storage` (`INSUFFICIENT_STORAGE`): Local SSD free storage is less than 10 GB.
- **Client Cancellation:** Supports `AbortController` cancellation; partial temporary files in `storage/temp/` are immediately unlinked upon disconnect or error.

### 5.2 `GET /api/v1/videos`
- **Purpose:** Lists all ingested videos with pagination, substring search, status filtering, and allowlisted column sorting.
- **Query Parameters:**
  - `search`: `string | null` (Case-insensitive substring search matching `filename` or `original_filename`).
  - `status`: `string | null` (Filter by video status, e.g., `READY`, `PROCESSING`, `FAILED`, `UPLOADED`; passing `ALL` or omitting returns all).
  - `sort_by`: `string` (Allowlisted sort field: `created_at`, `duration_seconds`, `filename`, `file_size_bytes`; default `created_at`).
  - `order`: `string` (`asc` or `desc`; default `desc`).
  - `page`: `int` (1-based page number, minimum 1; default 1).
  - `limit`: `int` (default 20, max 100).
- **Response Status:** `200 OK`.
- **Response Schema:** Standard paginated envelope with `items: list[VideoSummary]`, `total: int`, `limit: int`, `offset: int`.

### 5.3 `GET /api/v1/videos/{video_id}`
- **Purpose:** Returns comprehensive technical stream metadata, audio characteristics, SSD file verification, child entity counts, and pipeline status for a video.
- **Response Status:** `200 OK`.
- **Response Schema Additions (Phase 13):**
  - `container_format`: `str | null` (Container format, e.g. 'mov,mp4,m4a,3gp,3g2,mj2', 'matroska,webm').
  - `bitrate`: `int | null` (Total container bitrate in bits/sec).
  - `video_codec_profile`: `str | null` (e.g. 'High', 'Main', 'Baseline').
  - `pixel_format`: `str | null` (e.g. 'yuv420p', 'yuv422p10le').
  - `bit_depth`: `int | null` (Color bit depth, e.g. 8, 10).
  - `video_bitrate`: `int | null` (Video stream bitrate in bits/sec).
  - `rotation`: `int` (Display rotation angle: 0, 90, 180, 270).
  - `orientation`: `str` ('landscape', 'portrait', 'square').
  - `has_audio`: `bool` (True if media has at least one audio stream, False otherwise).
  - `audio_codec`: `str | null` (Nullable; null if video has no audio).
  - `audio_sample_rate`: `int | null` (e.g., 44100, 48000 Hz).
  - `audio_channels`: `int | null` (e.g., 1 for mono, 2 for stereo).
  - `channel_layout`: `str | null` (e.g., 'stereo', 'mono', '5.1').
  - `audio_bitrate`: `int | null` (Audio stream bitrate in bits/sec).
  - `metadata_status`: `str` ('PENDING', 'PROCESSING', 'COMPLETED', 'FAILED').
  - `metadata_extracted_at`: `str | null` (ISO 8601 UTC timestamp).
  - `file_exists`: `bool` (Real-time SSD verification of raw video file existence).
  - `processing_jobs_count`: `int` (Total associated background pipeline tasks).
  - `clips_count`: `int` (Total clips cut or configured from this video).
  - `transcripts_count`: `int` (Total transcript records).
  - `highlights_count`: `int` (Total algorithmic highlight candidates detected).
- **Errors:** `404 Not Found`.

### 5.4 `GET /api/v1/videos/{video_id}/stream`
- **Purpose:** Workstation-grade low-latency video streaming supporting RFC 9110 HTTP Range requests (`206 Partial Content`) for browser scrubbing.
- **Headers Handled:**
  - Standard slice: `Range: bytes=0-1048575`
  - Open-ended: `Range: bytes=1048576-`
  - Suffix range: `Range: bytes=-500`
- **Response Status:**
  - `206 Partial Content` (for valid Range requests)
  - `200 OK` (when Range header is omitted or malformed)
  - `416 Range Not Satisfiable` (when requested range is out of file bounds)
- **Headers Returned:**
  - `Content-Range: bytes 0-1048575/1048576000` (on 206)
  - `Accept-Ranges: bytes`
  - `Content-Type: video/mp4` (or `video/webm`, `video/x-matroska`, `video/quicktime`)
  - `Content-Length: <chunk_size>`
- **Security & Concurrency:**
  - Validates file resolution against `settings.STORAGE_DIR` to prevent path traversal attacks.
  - Streams in bounded 128 KB chunks to prevent high memory consumption during large file scrubbing.
- **Errors:** `404 Not Found`, `416 Range Not Satisfiable`.

### 5.5 `POST /api/v1/videos/{video_id}/metadata/refresh`
- **Purpose:** Triggers asynchronous re-probing of the source media file on disk via FFprobe and updates database stream characteristics.
- **Concurrency Control:** Guarded by active extraction lock; concurrent requests for the same `video_id` are rejected with `409 Conflict`.
- **Response Status:** `200 OK` with updated `VideoDetailResponse`.
- **Errors:**
  - `404 Not Found` (Video does not exist or physical file missing).
  - `409 Conflict` (`EXTRACTION_ALREADY_IN_PROGRESS`).

### 5.6 `DELETE /api/v1/videos/{video_id}`
- **Purpose:** Deletes video metadata and triggers SQLite foreign key cascading deletion of child jobs, transcripts, transcript segments, highlights, clips, and audio assets.
- **Query Parameter:**
  - `purge_files`: `bool = false` (When true, safely unlinks the raw ingested video file and extracted audio assets on SSD; defaults to false to preserve disk media. Rendered exports in `storage/exports/` are strictly preserved per ADR-008 unless separately purged).
- **Response Status:** `200 OK` with JSON envelope: `{"success": true, "id": str, "file_unlinked": bool}`.
- **Errors:** `404 Not Found`.

### 5.7 `POST /api/v1/videos/{video_id}/extract-audio`
- **Purpose:** Starts or queues background FFmpeg audio extraction converting video audio to standardized 16,000 Hz, 16-bit mono PCM WAV format for Faster-Whisper transcription.
- **Request Body (`AudioExtractionRequest`):**
  ```json
  {
    "stream_index": 1,
    "force_reextract": false
  }
  ```
- **Response Status:** `202 Accepted` (or `200 OK` if already completed and `force_reextract=false`).
- **Response Schema (`AudioExtractionJobResponse`):**
  ```json
  {
    "job_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
    "video_id": "e4b2d188-7f3c-4a3a-96e7-8b0108ec73d4",
    "status": "QUEUED",
    "progress_percent": 0.0,
    "current_step": "Audio extraction queued...",
    "audio_asset": null
  }
  ```
- **Errors:**
  - `400 Bad Request` (Video has no audio stream to extract).
  - `404 Not Found` (Video does not exist).
  - `409 Conflict` (Audio extraction is already in progress for this video).
  - `507 Insufficient Storage` (SSD free space < 10 GB).

### 5.8 `GET /api/v1/videos/{video_id}/audio`
- **Purpose:** Retrieves the preprocessed 16kHz mono PCM WAV audio asset metadata for an ingested video.
- **Response Status:** `200 OK`.
- **Response Schema (`AudioAssetResponse`):**
  ```json
  {
    "id": "c1f2e3d4-b5a6-4789-8012-3456789abcde",
    "video_id": "e4b2d188-7f3c-4a3a-96e7-8b0108ec73d4",
    "job_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d",
    "filename": "c1f2e3d4-b5a6-4789-8012-3456789abcde.wav",
    "format": "wav",
    "codec": "pcm_s16le",
    "sample_rate": 16000,
    "channels": 1,
    "channel_layout": "mono",
    "bit_depth": 16,
    "duration_seconds": 1824.5,
    "file_size_bytes": 58384000,
    "source_stream_index": 1,
    "status": "COMPLETED",
    "error_message": null,
    "created_at": "2026-11-23T14:05:00Z",
    "updated_at": "2026-11-23T14:05:00Z"
  }
  ```
- **Errors:** `404 Not Found` (No audio asset exists for this video).

### 5.9 `GET /api/v1/videos/{video_id}/audio/streams`
- **Purpose:** Inspects container audio streams via FFprobe and returns stream details including stream index, codec, channels, sample rate, layout, language tags, and default disposition.
- **Response Status:** `200 OK`.
- **Response Schema:** `List[AudioStreamInfo]`.

---

## 6. Module C: Processing Jobs & Queue Management

### 6.1 `POST /api/v1/videos/{video_id}/jobs`
- **Purpose:** Enqueues an asynchronous video pipeline job.
- **Request Body (`JobCreateRequest`):**
  ```json
  {
    "job_type": "FULL_PIPELINE",
    "transcription_model": "small",
    "spoken_language": "en",
    "min_clip_duration_s": 30,
    "max_clip_duration_s": 60
  }
  ```
- **Response Status:** `202 Accepted`.
- **Response Schema (`JobResponse`):**
  ```json
  {
    "id": "7b8e1a3c-5c8e-4b2a-bf34-9e8a7d6c5b4a",
    "video_id": "e4b2d188-7f3c-4a3a-96e7-8b0108ec73d4",
    "job_type": "FULL_PIPELINE",
    "status": "QUEUED",
    "progress_percent": 0.0,
    "current_step": "Job enqueued",
    "created_at": "2026-11-22T13:40:05Z"
  }
  ```

### 6.2 `GET /api/v1/videos/{video_id}/jobs`
- **Purpose:** Lists all historical and active jobs associated with a video.
- **Response Status:** `200 OK`.

### 6.3 `GET /api/v1/jobs/{job_id}`
- **Purpose:** Retrieves real-time execution status, current progress step, and error logs.
- **Response Status:** `200 OK`.

### 6.4 `POST /api/v1/jobs/{job_id}/cancel`
- **Purpose:** Cancels an active job, signals `SIGTERM` to the active FFmpeg/Whisper subprocess, and unlinks scratch files.
- **Response Status:** `200 OK`.
- **Response Schema:** `{ "status": "CANCELLED", "job_id": "..." }`.

### 6.5 `POST /api/v1/jobs/{job_id}/retry`
- **Purpose:** Retries an `INTERRUPTED` or `FAILED` job from the beginning.
- **Response Status:** `202 Accepted`.

### 6.6 `GET /api/v1/system/events` (Server-Sent Events)
- **Purpose:** Real-time push stream broadcasting pipeline progress and hardware telemetry to the frontend.
- **Content-Type:** `text/event-stream`.
- **SSE Event Protocol Specification:**

```
event: job_progress
data: {"job_id":"7b8e1a3c...","video_id":"e4b2d188...","step":"TRANSCRIBING","progress":45.0,"message":"Transcribing speech with Faster-Whisper (CUDA)"}

event: job_completed
data: {"job_id":"7b8e1a3c...","video_id":"e4b2d188...","status":"COMPLETED","total_highlights":8}

event: job_failed
data: {"job_id":"7b8e1a3c...","video_id":"e4b2d188...","error_code":"CUDA_OUT_OF_MEMORY","message":"Fell back to CPU"}

event: hardware_telemetry
data: {"gpu_vram_used_mb":1120,"gpu_vram_free_mb":2976,"cpu_load":24.0}
```

---

## 7. Module D: Speech Transcription

### 7.1 `GET /api/v1/videos/{video_id}/transcript`
- **Purpose:** Retrieves the active transcript summary and complete full-text body.
- **Response Status:** `200 OK`.
- **Response Schema (`TranscriptHeaderResponse`):**
  ```json
  {
    "id": "3c4d5e6f-7a8b-9c0d-1e2f-3a4b5c6d7e8f",
    "video_id": "e4b2d188-7f3c-4a3a-96e7-8b0108ec73d4",
    "model_name": "small",
    "language": "en",
    "full_text": "Welcome back to the podcast. Today we are talking about...",
    "word_count": 4250,
    "processing_time_seconds": 182.4,
    "created_at": "2026-11-22T13:43:00Z"
  }
  ```

### 7.2 `GET /api/v1/transcripts/{transcript_id}/segments`
- **Purpose:** Retrieves paginated sentence segments with complete word-level timing arrays for karaoke synchronization.
- **Query Parameters:** `limit: int = 100`, `offset: int = 0`.
- **Response Status:** `200 OK`.
- **Response Schema (`TranscriptSegmentListResponse`):**
  ```json
  {
    "items": [
      {
        "id": "seg_001",
        "segment_index": 0,
        "start_ms": 1200,
        "end_ms": 4800,
        "text": "The single biggest mistake creators make is waiting.",
        "avg_confidence": 0.96,
        "words": [
          {"word": "The", "start_ms": 1200, "end_ms": 1400, "prob": 0.99},
          {"word": "single", "start_ms": 1420, "end_ms": 1780, "prob": 0.98},
          {"word": "biggest", "start_ms": 1800, "end_ms": 2200, "prob": 0.97},
          {"word": "mistake", "start_ms": 2220, "end_ms": 2700, "prob": 0.96},
          {"word": "creators", "start_ms": 2720, "end_ms": 3200, "prob": 0.95},
          {"word": "make", "start_ms": 3220, "end_ms": 3600, "prob": 0.98},
          {"word": "is", "start_ms": 3620, "end_ms": 3900, "prob": 0.99},
          {"word": "waiting.", "start_ms": 3920, "end_ms": 4800, "prob": 0.94}
        ]
      }
    ],
    "total": 340
  }
  ```

### 7.3 `PATCH /api/v1/transcripts/{transcript_id}/segments/{segment_id}`
- **Purpose:** In-place edit of misheard segment words.
- **Request Body (`SegmentUpdateRequest`):**
  ```json
  {
    "text": "The single biggest mistake editors make is waiting."
  }
  ```
- **Response Status:** `200 OK`.

### 7.4 `POST /api/v1/videos/{video_id}/transcribe`
- **Purpose:** Re-runs transcription on a video with custom model parameters (`base`, `small`, `medium`).
- **Response Status:** `202 Accepted`.

---

## 8. Module E: Highlight Detection & Scoring

### 8.1 `POST /api/v1/videos/{video_id}/highlights/detect` & `POST /api/v1/highlights/detect`
- **Purpose:** Submits an asynchronous AI highlight detection job to the sequential `JobQueueManager`.
- **Request Body (`HighlightDetectionRequest`):**
  ```json
  {
    "target_duration_presets": ["15-30", "30-60", "60-90"],
    "min_duration_seconds": 15.0,
    "max_duration_seconds": 90.0,
    "min_score": 50.0,
    "max_results": 10,
    "overlap_threshold": 0.45,
    "hook_weight": 0.30,
    "coherence_weight": 0.30,
    "density_weight": 0.25,
    "sentiment_weight": 0.15,
    "force_redetect": false
  }
  ```
- **Response Status:** `202 Accepted`.
- **Response Schema (`HighlightDetectionJobResponse`):**
  ```json
  {
    "job_id": "8f1a2b3c-...",
    "video_id": "e4b2d188...",
    "status": "PENDING",
    "progress_percent": 0.0,
    "current_step": "Highlight detection job queued...",
    "created_at": "2026-11-24T00:00:00Z"
  }
  ```

### 8.2 `GET /api/v1/videos/{video_id}/highlights` & `GET /api/v1/highlights/{video_id}`
- **Purpose:** Retrieves all algorithmically detected highlights ranked by rank and composite score.
- **Query Parameters:** `min_score` (float), `status` (string), `category` (string).
- **Response Status:** `200 OK`.
- **Response Schema (`HighlightListResponse`):**
  ```json
  {
    "video_id": "e4b2d188...",
    "total": 1,
    "highlights": [
      {
        "id": "h_9a8b7c6d",
        "video_id": "e4b2d188...",
        "transcript_id": "t_1a2b3c4d",
        "start_ms": 45000,
        "end_ms": 75000,
        "duration_ms": 30000,
        "hook_sentence": "The single biggest mistake creators make is waiting.",
        "summary": "The single biggest mistake creators make is waiting. ... That is why testing is crucial.",
        "transcript_excerpt": "The single biggest mistake creators make is waiting. You need to start immediately.",
        "hook_score": 92.5,
        "coherence_score": 88.0,
        "density_score": 84.0,
        "sentiment_score": 78.0,
        "composite_score": 87.2,
        "rank": 1,
        "scoring_version": "v1",
        "explanation": "Opens with a provocative assertion followed by self-contained narrative flow.",
        "warnings": [],
        "detection_metadata": { "wpm": 155.0, "filler_ratio": 0.01 },
        "category": "Insight",
        "detection_method": "HEURISTIC",
        "status": "CANDIDATE",
        "reviewed_at": null,
        "rejection_reason": null,
        "created_at": "2026-11-24T00:00:00Z",
        "updated_at": "2026-11-24T00:00:00Z"
      }
    ]
  }
  ```

### 8.3 `GET /api/v1/highlights/detail/{highlight_id}`
- **Purpose:** Retrieves detailed scoring breakdown, explanations, warnings, and metadata for a specific highlight.
- **Response Status:** `200 OK`.
- **Response Schema:** `HighlightResponse`.

### 8.4 `PATCH /api/v1/highlights/{highlight_id}`
- **Purpose:** Allows manual fine-tuning of highlight start/end timestamps, summary, or status.
- **Request Body (`HighlightUpdateRequest`):**
  ```json
  {
    "start_ms": 44500,
    "end_ms": 74500,
    "summary": "Updated summary description"
  }
  ```
- **Response Status:** `200 OK`.

### 8.5 `POST /api/v1/highlights/{highlight_id}/accept`
- **Purpose:** Marks candidate highlight as `ACCEPTED` for clipping and sets `reviewed_at`.
- **Response Status:** `200 OK`.

### 8.6 `POST /api/v1/highlights/{highlight_id}/reject`
- **Purpose:** Marks candidate highlight as `REJECTED` with an optional `rejection_reason`.
- **Request Body (`HighlightRejectRequest`):**
  ```json
  {
    "rejection_reason": "Hook sentence was not punchy enough."
  }
  ```
- **Response Status:** `200 OK`.

---

## 9. Module F: Interactive Clips & Studio

### 9.1 `POST /api/v1/clips`
- **Purpose:** Creates a new clip from a highlight or custom timestamp selection.
- **Request Body (`ClipCreateRequest`):**
  ```json
  {
    "video_id": "e4b2d188-7f3c-4a3a-96e7-8b0108ec73d4",
    "highlight_id": "h_9a8b7c6d",
    "title": "The Biggest Creator Mistake",
    "start_ms": 44500,
    "end_ms": 82500,
    "aspect_ratio_mode": "BLUR_PAD",
    "subtitle_style_preset": "KARAOKE_AMBER"
  }
  ```
- **Response Status:** `201 Created`.

### 9.2 `GET /api/v1/videos/{video_id}/clips`
- **Purpose:** Lists all configured clips for a video.
- **Response Status:** `200 OK`.

### 9.3 `GET /api/v1/clips/{clip_id}`
- **Purpose:** Retrieves full studio configuration for editing, including parent source video bounds (`video_duration_ms`, `source_width`, `source_height`, `source_fps`, `source_has_audio`), last-rendered baseline (`rendered_start_ms`, `rendered_end_ms`, `rendered_conversion_mode`), and `media_needs_rerender` sync status.
- **Response Status:** `200 OK`.

### 9.4 `PATCH /api/v1/clips/{clip_id}`
- **Purpose:** Real-time update of title, source trim boundaries (`start_ms`, `end_ms`), framing `conversion_mode` (`BLUR_PAD`, `CROP_CENTER`, `FIT_LETTERBOX`), and subtitle metadata.
- **Validation & Guards (Phase 19):**
  - Rejects blank titles (`422`), reversed/short boundaries (`< 5000 ms`, `422`), `end_ms` exceeding parent `Video.duration_seconds` (`422`), and unrecognized conversion modes (`422`).
  - Rejects mutations while the clip is `QUEUED`/`PROCESSING` or while structural boundary/framing changes conflict with an active `QUEUED`/`RENDERING` burn-in `ExportJob` (`409 Conflict`).
  - Structural edits preserve `rendered_*` fields cleanly so `media_needs_rerender=true` accurately signals that the physical 9:16 MP4 on disk must be re-rendered before burn-in export.
- **Request Body (`ClipUpdateRequest`):**
  ```json
  {
    "title": "Stop Waiting — Create Now",
    "start_ms": 44000,
    "end_ms": 81500,
    "conversion_mode": "CROP_CENTER",
    "aspect_ratio_mode": "CROP_CENTER"
  }
  ```
- **Response Status:** `200 OK`.

### 9.5 `POST /api/v1/clips/{clip_id}/render` (Phase 19)
- **Purpose:** Applies optional title, boundary, and framing mode updates to an **existing** clip and enqueues in-place 9:16 vertical MP4 rendering (`CLIP_GENERATION`) via sequential `JobQueueManager` without creating duplicate clip records.
- **Guards:** Enforces `Video` duration bounds (`422`), valid framing modes (`422`), active job conflict check (`409`), and active export conflict check (`409`).
- **Response Status:** `202 Accepted` returning `{ job_id, clip_id, video_id, status, message, clip }`.

### 9.6 `DELETE /api/v1/clips/{clip_id}`
- **Purpose:** Deletes clip record and intermediate asset on disk.
- **Response Status:** `200 OK`.

### 9.7 `GET /api/v1/clips/{clip_id}/subtitles.ass`
- **Purpose:** Returns the dynamically compiled UTF-8 ASS subtitle file for the clip's active subtitle track (activated in Phase 18.3, `404 RESOURCE_NOT_FOUND` if no active subtitle track exists).
- **Content-Type:** `text/x-ssa; charset=utf-8`.
- **Related Phase 18 Subtitle Endpoints (Defined in `docs/19-SUBTITLE-API-CONTRACTS.md`):**
  - `POST /api/v1/clips/{clip_id}/subtitles/generate`
  - `GET /api/v1/clips/{clip_id}/subtitles`
  - `PUT /api/v1/clips/{clip_id}/subtitles/style` & `/reset`
  - `POST/PUT/DELETE /api/v1/clips/{clip_id}/subtitles/events*`

---

## 10. Module G: Export & Subtitle Burn-In Rendering (`/exports` & `/clips/{clip_id}/export`)

### 10.1 `POST /api/v1/clips/{clip_id}/export` & `POST /api/v1/exports`
- **Purpose:** Validates clip completion and compiled ASS subtitles, creates `ExportJob` + sequential `ProcessingJob` (`SUBTITLE_BURN_IN`), and queues FFmpeg `libass` subtitle burn-in rendering with runtime `h264_nvenc` / `libx264` detection.
- **Request Body:**
  - On `/clips/{clip_id}/export` (optional JSON): `{"force_cpu": false}`
  - On `/exports` (required JSON): `{"clip_id": "<uuid>", "force_cpu": false}`
- **Response Status:** `202 Accepted`.
- **Response Schema (`ExportTriggerResponse`):**
  ```json
  {
    "job_id": "proc_uuid",
    "export_id": "exp_uuid",
    "clip_id": "clip_5e6f7g8h",
    "video_id": "e4b2d188...",
    "status": "QUEUED",
    "encoder": "libx264",
    "message": "Subtitle burn-in export job successfully enqueued.",
    "export": {
      "id": "exp_uuid",
      "clip_id": "clip_5e6f7g8h",
      "video_id": "e4b2d188...",
      "output_filename": "The_Biggest_Creator_Mistake_exp_uuid_subtitled.mp4",
      "output_path": "storage/exports/exp_uuid.mp4",
      "resolution": "1080x1920",
      "fps": 30.0,
      "encoder": "libx264",
      "status": "QUEUED",
      "progress_percent": 0.0,
      "file_exists": false
    }
  }
  ```

### 10.2 `GET /api/v1/exports/{export_id}`
- **Purpose:** Checks real-time export status (`QUEUED`, `RENDERING`, `COMPLETED`, `FAILED`, `CANCELLED`), progress percentage, encoder backend, render duration, and verified file presence (`file_exists` only `true` once `COMPLETED` and non-empty inside `storage/exports/`).
- **Optional Query Parameter:** `clip_id` (when supplied, returns `404` if export belongs to a different clip).
- **Response Status:** `200 OK` / `404 Not Found`.

### 10.3 `GET /api/v1/exports`
- **Purpose:** Lists export records with pagination, search, sorting, and filters (`clip_id`, `video_id`, `status`).
- **Response Status:** `200 OK`.

### 10.4 `GET /api/v1/exports/{export_id}/stream`
- **Purpose:** Streams the validated burned-subtitle 1080x1920 MP4 with HTTP 200 / `206 Partial Content` byte-range support (`416 Range Not Satisfiable` on invalid range headers). Strictly blocked (`409 Conflict`) unless `status == "COMPLETED"`, and rejects paths outside `storage/exports/` (`400 Bad Request`).
- **Optional Query Parameter:** `clip_id` ownership check (`404` mismatch).
- **Response Status:** `200 OK` / `206 Partial Content`.

### 10.5 `GET /api/v1/exports/{export_id}/download`
- **Purpose:** Serves the validated rendered MP4 as an attachment download. Strictly blocked (`409 Conflict`) unless `status == "COMPLETED"`, and enforces `storage/exports/` containment + optional `?clip_id` ownership verification.
- **Headers:** `Content-Disposition: attachment; filename="<output_filename>"`.
- **Response Status:** `200 OK`.

### 10.6 `POST /api/v1/exports/{export_id}/cancel`
- **Purpose:** Cancels a `QUEUED` or `RENDERING` export job (prior to final promotion commit), terminates active FFmpeg subprocesses, removes temporary `.tmp.mp4` artifacts, and marks linked `ExportJob` and `ProcessingJob` `CANCELLED`.
- **Response Status:** `200 OK` (`409 Conflict` once final promotion/completion or terminal state is reached).

### 10.7 `DELETE /api/v1/exports/{export_id}`
- **Purpose:** Deletes an export record from the database (`409 Conflict` while active `QUEUED`/`RENDERING`) and optionally removes its rendered MP4 file strictly within `storage/exports/`.
- **Query Parameter:**
  - `delete_file`: `bool = false` (When true, unlinks the rendered MP4 file only if contained inside `storage/exports/`).
- **Response Status:** `200 OK` with JSON envelope: `{"success": true, "id": str, "file_unlinked": bool}`.
- **Errors:** `404 Not Found`, `409 Conflict`.

---

## 11. Module H: Storage & Maintenance

### 11.1 `GET /api/v1/storage/usage`
- **Purpose:** Retrieves a detailed breakdown of local disk space consumed by Clipsly.
- **Response Status:** `200 OK`.
- **Response Schema (`StorageUsageResponse`):**
  ```json
  {
    "total_storage_bytes": 5368709120,
    "uploads_bytes": 4294967296,
    "audio_bytes": 209715200,
    "clips_bytes": 314572800,
    "exports_bytes": 524288000,
    "temp_bytes": 25165824,
    "database_bytes": 8388608
  }
  ```

### 11.2 `GET /api/v1/storage/disk-space`
- **Purpose:** Checks available physical NVMe SSD capacity and safety thresholds.
- **Response Status:** `200 OK`.
- **Response Schema (`DiskSpaceResponse`):**
  ```json
  {
    "free_bytes": 137438953472,
    "total_bytes": 512110190592,
    "free_gb": 128.0,
    "status": "SAFE",
    "can_upload": true
  }
  ```

### 11.3 `POST /api/v1/storage/cleanup`
- **Purpose:** Purges orphaned scratch files in `storage/temp/` and intermediate cuts in `storage/clips/`.
- **Request Body (`StorageCleanupRequest`):**
  ```json
  {
    "purge_temp": true,
    "purge_intermediate_clips": true
  }
  ```
- **Response Status:** `200 OK`.
- **Response Schema:** `{ "reclaimed_bytes": 339738624, "status": "SUCCESS" }`.

### 11.4 `POST /api/v1/system/backup`
- **Purpose:** Executes a non-blocking hot SQLite snapshot to `data/backups/`.
- **Response Status:** `200 OK`.
- **Response Schema:** `{ "backup_file": "clipsly_backup_20261122.db", "status": "COMPLETED" }`.

---

## 12. Frontend-Backend Communication & TypeScript Types

The React frontend communicates via a typed Axios client configured with base URL `http://127.0.0.1:8000/api/v1`:

```typescript
// frontend/src/types/api.ts

export interface Video {
  id: string;
  filename: string;
  original_filename: string;
  file_size_bytes: number;
  duration_seconds: number;
  width: number;
  height: number;
  fps: number;
  status: 'UPLOADED' | 'PROBED' | 'PROCESSING' | 'READY' | 'ERROR';
  created_at: string;
}

export interface WordToken {
  word: string;
  start_ms: number;
  end_ms: number;
  prob: number;
}

export interface TranscriptSegment {
  id: string;
  segment_index: number;
  start_ms: number;
  end_ms: number;
  text: string;
  words: WordToken[];
}

export interface Highlight {
  id: string;
  video_id: string;
  start_ms: number;
  end_ms: number;
  duration_ms: number;
  hook_sentence: string;
  composite_score: number;
  category: string;
  status: 'CANDIDATE' | 'ACCEPTED' | 'DISCARDED';
}

export interface Clip {
  id: string;
  video_id: string;
  title: string;
  start_ms: number;
  end_ms: number;
  duration_ms: number;
  aspect_ratio_mode: 'BLUR_PAD' | 'CENTER_CROP';
  subtitle_enabled: boolean;
  subtitle_style_preset: string;
  subtitle_font_family: string;
  subtitle_font_size: number;
  subtitle_highlight_color: string;
  subtitle_vertical_position: 'BOTTOM' | 'MIDDLE' | 'TOP';
}
```

---

## 13. API Security & Localhost Restrictions

1. **Localhost Binding:** Binds strictly to `127.0.0.1:8000`. Inbound requests from LAN IPs are refused.
2. **CORS Policy:** Whitelist restricted to `http://localhost:5173` and `http://127.0.0.1:5173` (Vite dev server).
3. **No Auth Overhead:** As a sovereign, single-user desktop application, passwords and JWTs are omitted.
4. **External API Key Masking:** In `GET /api/v1/system/settings`, external LLM keys are masked as `sk-...[last 4 chars]` to prevent display leakage.

---

## 14. Architecture Decision Records for API Tier

### ADR-009: Unified REST + Server-Sent Events (SSE) Architecture
- **Context:** Long tasks (transcription, rendering) require real-time progress without polling overhead.
- **Options Considered:** (A) WebSockets, (B) Long-Polling, (C) SSE + REST.
- **Selected Decision:** **Option C (SSE + REST).**
- **Reason:** SSE is lightweight, operates over standard HTTP, auto-reconnects natively, and avoids bidirectional WebSocket state complexity for unilateral progress updates.
- **Status:** **APPROVED.**

### ADR-010: Standardized Millisecond Timecode Representation
- **Context:** Subtitle synchronization and video cutting require sub-second precision.
- **Options Considered:** (A) Floating-point seconds (e.g., `12.456`), (B) Integer milliseconds (e.g., `12456`).
- **Selected Decision:** **Option B (Integer milliseconds).**
- **Reason:** Floating-point representations introduce IEEE 754 rounding errors during JSON serialization. Integer milliseconds guarantee exact sample alignment.
- **Status:** **APPROVED.**

---

## 15. Current Status & Next Steps

- **Status:** **PHASE 08 COMPLETED & VERIFIED.**
- **Implementation Highlights:**
  - Standardized JSON error response envelope (`error_code`, `detail`, `error: {code, message, details}`) active across all exception handlers.
  - Core v1 API routers registered under `/api/v1` (`system`, `videos`, `jobs`, `transcripts`, `highlights`, `clips`, `exports`).
  - Implemented endpoints read/write to the SQLite database with async SQLAlchemy sessions.
  - Unimplemented feature endpoints return honest 501 Not Implemented responses detailing the activation phase.
  - End-to-end API test suite passing in `backend/tests/test_api_v1_endpoints.py` and `backend/tests/test_error_handling.py`.
- **Immediate Next Step:** Proceed to **Phase 09 (Media Pipeline & Chunked Ingestion Architecture)** upon user approval.

---

## 16. Module I: AI Auto Clips Workflow (`/api/v1/ai-clips`)

- `POST /api/v1/ai-clips/videos/{video_id}/run` -> `202 Accepted`: Validates video duration/audio presence and queues sequential full-video analysis + optional multi-clip generation (`auto_generate_clips` default `true`; `false` stops at `CANDIDATES_READY`).
- `GET /api/v1/ai-clips/videos/{video_id}/batches` -> `200 OK`: Lists AI Auto Clips batch runs for a video ordered newest first.
- `GET /api/v1/ai-clips/batches/{batch_id}` -> `200 OK`: Returns live batch progress, current stage, counters, and ranked candidate items with joined highlight and clip metadata.
- `PATCH /api/v1/ai-clips/batches/{batch_id}/items/{item_id}` -> `200 OK`: Updates candidate selection (`is_selected`), `conversion_mode`, or `subtitle_preset`.
- `POST /api/v1/ai-clips/batches/{batch_id}/generate` -> `202 Accepted`: Generates vertical MP4s + subtitles for selected non-completed candidates.
- `POST /api/v1/ai-clips/batches/{batch_id}/retry` -> `202 Accepted`: Retries failed/cancelled/pending selected candidates without duplicating completed clips.
- `POST /api/v1/ai-clips/batches/{batch_id}/items/{item_id}/regenerate` -> `202 Accepted`: Regenerates a single candidate clip in place.
- `POST /api/v1/ai-clips/batches/{batch_id}/cancel` -> `200 OK`: Cooperatively cancels active FFmpeg/Whisper/highlight child tasks and remaining pending batch items while preserving completed clips.

---

## 17. Module J: V1.2 Social Publishing, OAuth & Rights API (`/api/v1/publishing`)

- `GET /api/v1/publishing/config`, `PUT /api/v1/publishing/config`: Read/update global `auto_publish_enabled`, platform toggles, `default_privacy`, `channel_description_template`, non-empty `mandatory_disclaimer`, `disclaimer_required`, and encrypted OAuth App Client IDs/Secrets.
- `GET /api/v1/publishing/accounts`, `PATCH /api/v1/publishing/accounts/{account_id}`, `DELETE /api/v1/publishing/accounts/{account_id}`: List connected accounts (tokens/secrets never serialized), update selection or temporary HTTPS media consent, or disconnect and wipe tokens.
- `POST /api/v1/publishing/oauth/{platform}/start`, `GET /api/v1/publishing/oauth/{platform}/callback`: PKCE/CSRF OAuth 2.0 initiation and callback for `youtube` and `instagram` (enforcing Professional account eligibility).
- `GET /api/v1/publishing/clips/{clip_id}/rights`, `PUT /api/v1/publishing/clips/{clip_id}/rights`: Manage per-clip Copyright & Content Rights Checklist (`RIGHTS_CONFIRMED`, `REVIEW_REQUIRED`, `RIGHTS_UNKNOWN`).
- `GET /api/v1/publishing/jobs`, `POST /api/v1/publishing/jobs`, `GET /api/v1/publishing/jobs/{job_id}`: Prepare and inspect multi-platform publishing queue & history jobs with context-grounded metadata and mandatory disclaimer.
- `PUT /api/v1/publishing/jobs/{job_id}/targets/{target_id}`, `POST /api/v1/publishing/jobs/{job_id}/regenerate`: Edit or regenerate platform metadata while enforcing `disclaimer_required` lock (`422` if mandatory disclaimer removed).
- `POST /api/v1/publishing/jobs/{job_id}/publish`, `POST /api/v1/publishing/jobs/{job_id}/cancel`, `GET /api/v1/publishing/jobs/{job_id}/manual-package`: Execute/schedule/retry failed targets (`409` if rights unconfirmed), cancel pending uploads, or fetch downloadable MP4 + copy-ready captions.
- `GET /api/v1/publishing/temp-media/{token}`: Consent- and expiry-gated MP4 fetch endpoint for Instagram Graph container creation (revoked immediately upon completion/failure).
- Also added `GET /api/v1/subtitles/languages` listing supported subtitle modes (`hinglish` default, `english`, `hindi`, `auto`).
