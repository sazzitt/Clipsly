# Clipsly Phase 18 — Subtitle API Contracts & Data Model Specification

## 1. Specification Overview

This document defines the REST API endpoints, Pydantic v2 schemas, and relational database data models for the **Clipsly Subtitle & Caption Engine (Phase 18)**.

All endpoints strictly follow Clipsly's API conventions:
- Base prefix: `/api/v1/`
- JSON payloads with `camelCase` or standard Pydantic snake_case serialization matching existing endpoints.
- Consistent error envelopes conforming to `ErrorResponse` (`error_code`, `detail`, `error`).
- Local loopback isolation (`127.0.0.1`).

---

## 2. Database Schema & Entities

The subtitle architecture introduces two primary normalized tables (`subtitle_tracks` and `subtitle_events`) and one declarative configuration table (`subtitle_presets`).

```
+-----------------------------------------------------------------------------------------+
|                                SUBTITLE RELATIONAL SCHEMA                               |
+-----------------------------------------------------------------------------------------+
|                                                                                         |
|   CLIPS (Existing)                                                                      |
|   - id (PK)                                                                             |
|   - video_id (FK -> videos.id)                                                          |
|   - start_ms, end_ms, duration_ms                                                       |
|                                                                                         |
|       | 1                                                                               |
|       |                                                                                 |
|       | 0..N (Cascade Delete)                                                           |
|       v                                                                                 |
|   SUBTITLE_TRACKS                                                                       |
|   - id: VARCHAR(36) PK                                                                  |
|   - clip_id: VARCHAR(36) FK -> clips.id ON DELETE CASCADE                               |
|   - transcript_id: VARCHAR(36) FK -> transcripts.id ON DELETE SET NULL                  |
|   - preset_name: VARCHAR(64) NOT NULL DEFAULT 'KARAOKE_AMBER'                           |
|   - is_enabled: BOOLEAN NOT NULL DEFAULT 1                                              |
|   - is_active: BOOLEAN NOT NULL DEFAULT 1                                               |
|   - language: VARCHAR(16) NOT NULL DEFAULT 'en'                                         |
|   - ass_file_path: VARCHAR(512) NULL                                                    |
|   - compile_status: VARCHAR(32) NOT NULL DEFAULT 'DRAFT'                                |
|   - custom_style_overrides: TEXT NULL (JSON Object)                                     |
|   - created_at, updated_at                                                              |
|                                                                                         |
|       | 1                                                                               |
|       |                                                                                 |
|       | 1..N (Cascade Delete)                                                           |
|       v                                                                                 |
|   SUBTITLE_EVENTS                                                                       |
|   - id: VARCHAR(36) PK                                                                  |
|   - track_id: VARCHAR(36) FK -> subtitle_tracks.id ON DELETE CASCADE                     |
|   - sequence_index: INTEGER NOT NULL                                                    |
|   - start_ms: INTEGER NOT NULL (Clip-relative)                                          |
|   - end_ms: INTEGER NOT NULL (Clip-relative)                                            |
|   - text: TEXT NOT NULL                                                                 |
|   - words_json: TEXT NOT NULL (JSON array of word objects with karaoke timings)         |
|   - style_name: VARCHAR(64) NOT NULL DEFAULT 'Default'                                  |
|   - is_modified: BOOLEAN NOT NULL DEFAULT 0                                             |
|                                                                                         |
+-----------------------------------------------------------------------------------------+
```

### 2.1 Table: `subtitle_tracks`
Represents a generated or customized subtitle track associated with a specific clip.

| Column | Type | Nullable | Constraints / Defaults | Description |
|---|---|---|---|---|
| `id` | `VARCHAR(36)` | No | PK, UUIDv4 | Subtitle track identifier |
| `clip_id` | `VARCHAR(36)` | No | FK -> `clips.id` ON DELETE CASCADE | Associated clip |
| `transcript_id` | `VARCHAR(36)` | Yes | FK -> `transcripts.id` ON DELETE SET NULL | Source transcript |
| `preset_name` | `VARCHAR(64)` | No | Default: `'KARAOKE_AMBER'` | Active style preset |
| `is_enabled` | `BOOLEAN` | No | Default: `1` | Whether subtitles appear in renders |
| `is_active` | `BOOLEAN` | No | Default: `1` | Currently selected track |
| `language` | `VARCHAR(16)` | No | Default: `'en'` | BCP-47 language tag |
| `ass_file_path` | `VARCHAR(512)` | Yes | Nullable | Path to compiled `.ass` on disk |
| `compile_status` | `VARCHAR(32)` | No | Default: `'DRAFT'` | `DRAFT`, `COMPILED`, `ERROR` |
| `custom_style_overrides` | `TEXT` | Yes | Nullable | JSON object containing styling overrides |
| `created_at` | `DATETIME` | No | `CURRENT_TIMESTAMP` | Creation timestamp |
| `updated_at` | `DATETIME` | No | `CURRENT_TIMESTAMP` | Last updated timestamp |

### 2.2 Table: `subtitle_events`
Stores parsed, line-level dialogue bursts with word timings for interactive client editing.

| Column | Type | Nullable | Constraints / Defaults | Description |
|---|---|---|---|---|
| `id` | `VARCHAR(36)` | No | PK, UUIDv4 | Event line identifier |
| `track_id` | `VARCHAR(36)` | No | FK -> `subtitle_tracks.id` ON DELETE CASCADE | Parent subtitle track |
| `sequence_index` | `INTEGER` | No | Check: `>= 0` | 0-based ordering within track |
| `start_ms` | `INTEGER` | No | Check: `>= 0` | Line start time relative to clip (ms) |
| `end_ms` | `INTEGER` | No | Check: `> start_ms` | Line end time relative to clip (ms) |
| `text` | `TEXT` | No | Plain string | Full unformatted text of caption line |
| `words_json` | `TEXT` | No | JSON Array string | Word array: `[{"word":"The","start_ms":0,"end_ms":300,"duration_cs":30}]` |
| `style_name` | `VARCHAR(64)` | No | Default: `'Default'` | Style identifier |
| `is_modified` | `BOOLEAN` | No | Default: `0` | Set to 1 if manually edited by user |

---

## 3. API Endpoints Specification

### 3.1 `POST /api/v1/clips/{clip_id}/subtitles/generate`
Synchronizes transcript words with clip boundaries, generates caption chunks, compiles `.ass` file, and creates database records.

- **Request Headers:** `Content-Type: application/json`
- **Request Body:**
  ```json
  {
    "preset_name": "KARAOKE_AMBER",
    "vertical_position": "BOTTOM",
    "max_words_per_line": 4,
    "force_realign": false
  }
  ```
- **Response Status:** `201 Created`
- **Response Schema:**
  ```json
  {
    "id": "7f8b9c2a-1122-3344-5566-778899aabbcc",
    "clip_id": "d4377c85-a326-4659-8d0a-e245b7529c6b",
    "preset_name": "KARAOKE_AMBER",
    "is_enabled": true,
    "event_count": 8,
    "total_words": 32,
    "compile_status": "COMPILED",
    "ass_download_url": "/api/v1/clips/d4377c85-a326-4659-8d0a-e245b7529c6b/subtitles.ass",
    "created_at": "2026-11-24T03:30:00Z"
  }
  ```

---

### 3.2 `GET /api/v1/clips/{clip_id}/subtitles`
Retrieves the active subtitle track and all child caption events for the Studio UI timeline.

- **Response Status:** `200 OK`
- **Response Schema:**
  ```json
  {
    "id": "7f8b9c2a-1122-3344-5566-778899aabbcc",
    "clip_id": "d4377c85-a326-4659-8d0a-e245b7529c6b",
    "preset_name": "KARAOKE_AMBER",
    "is_enabled": true,
    "compile_status": "COMPILED",
    "custom_style_overrides": {
      "font_size": 88,
      "primary_color": "#FFFFFF",
      "highlight_color": "#F59E0B"
    },
    "events": [
      {
        "id": "e1-8899-aabb",
        "sequence_index": 0,
        "start_ms": 0,
        "end_ms": 2150,
        "text": "The secret to productivity",
        "words": [
          { "word": "The", "start_ms": 0, "end_ms": 300, "duration_cs": 30 },
          { "word": "secret", "start_ms": 320, "end_ms": 770, "duration_cs": 45 },
          { "word": "to", "start_ms": 800, "end_ms": 1050, "duration_cs": 25 },
          { "word": "productivity", "start_ms": 1080, "end_ms": 2150, "duration_cs": 107 }
        ],
        "is_modified": false
      }
    ]
  }
  ```

---

### 3.3 `PUT /api/v1/clips/{clip_id}/subtitles`
Updates high-level subtitle settings (preset, active toggle, vertical position, or global styling overrides) and triggers background ASS re-compilation.

- **Request Body:**
  ```json
  {
    "preset_name": "MODERN",
    "is_enabled": true,
    "vertical_position": "BOTTOM",
    "custom_style_overrides": {
      "font_family": "Montserrat",
      "font_size": 92,
      "highlight_color": "#06B6D4"
    }
  }
  ```
- **Response Status:** `200 OK`

---

### 3.4 `PUT /api/v1/clips/{clip_id}/subtitles/events/{event_id}`
Allows in-place editing of transcript text or timing boundaries for a specific caption burst in the Studio UI without re-running transcription.

- **Request Body:**
  ```json
  {
    "text": "The secret to 10x productivity",
    "start_ms": 0,
    "end_ms": 2200
  }
  ```
- **Response Status:** `200 OK`
- **Behavior:** Recalculates word durations evenly across modified words, marks `is_modified = 1`, and re-compiles the `.ass` file.

---

### 3.5 `GET /api/v1/clips/{clip_id}/subtitles.ass`
Downloads or streams the compiled `.ass` subtitle file directly.

- **Response Status:** `200 OK`
- **Content-Type:** `text/x-ssa; charset=utf-8`
- **Headers:** `Content-Disposition: attachment; filename="{clip_id}.ass"`
- **Response Body:** Raw UTF-8 encoded ASS v4.00+ script string.

---

### 3.6 `GET /api/v1/subtitles/presets`
Lists all six built-in subtitle styling presets with their complete typography, colors, and layout metrics.

- **Response Status:** `200 OK`
- **Response Schema:**
  ```json
  {
    "presets": [
      {
        "id": "MINIMAL",
        "name": "Minimal",
        "description": "Clean, unobtrusive captions with subtle outline for maximum clarity.",
        "font_family": "Arial",
        "font_size": 68,
        "is_bold": false,
        "is_italic": false,
        "primary_color": "&H00FFFFFF",
        "primary_color_hex": "#FFFFFF",
        "secondary_color": "&H00E0E0E0",
        "secondary_color_hex": "#E0E0E0",
        "outline_color": "&H00000000",
        "outline_color_hex": "#000000",
        "back_color": "&H80000000",
        "back_color_hex": "#00000080",
        "outline_width": 2.0,
        "shadow_depth": 0.0,
        "alignment": 2,
        "margin_l": 100,
        "margin_r": 100,
        "margin_v": 280,
        "spacing": 1.0,
        "border_style": 1,
        "karaoke_mode": "none"
      },
      {
        "id": "MODERN",
        "name": "Modern",
        "description": "Crisp contemporary styling with golden highlight accents.",
        "font_family": "Montserrat",
        "font_size": 76,
        "is_bold": true,
        "is_italic": false,
        "primary_color": "&H00FFFFFF",
        "primary_color_hex": "#FFFFFF",
        "secondary_color": "&H0000D7FF",
        "secondary_color_hex": "#FFD700",
        "outline_color": "&H00000000",
        "outline_color_hex": "#000000",
        "back_color": "&H80000000",
        "back_color_hex": "#00000080",
        "outline_width": 4.0,
        "shadow_depth": 2.0,
        "alignment": 2,
        "margin_l": 100,
        "margin_r": 100,
        "margin_v": 320,
        "spacing": 1.5,
        "border_style": 1,
        "karaoke_mode": "kf"
      },
      {
        "id": "BOLD",
        "name": "Bold",
        "description": "High-impact, punchy punchy captions with thick stroke for maximum visibility.",
        "font_family": "Impact",
        "font_size": 92,
        "is_bold": true,
        "is_italic": false,
        "primary_color": "&H0000FFFF",
        "primary_color_hex": "#FFFF00",
        "secondary_color": "&H00FFFFFF",
        "secondary_color_hex": "#FFFFFF",
        "outline_color": "&H00000000",
        "outline_color_hex": "#000000",
        "back_color": "&H99000000",
        "back_color_hex": "#00000099",
        "outline_width": 8.0,
        "shadow_depth": 4.0,
        "alignment": 2,
        "margin_l": 80,
        "margin_r": 80,
        "margin_v": 360,
        "spacing": 2.0,
        "border_style": 1,
        "karaoke_mode": "kf"
      },
      {
        "id": "KARAOKE_AMBER",
        "name": "Karaoke Amber",
        "description": "Dynamic word-by-word karaoke sweep glowing with warm amber highlights.",
        "font_family": "Montserrat",
        "font_size": 84,
        "is_bold": true,
        "is_italic": false,
        "primary_color": "&H00FFFFFF",
        "primary_color_hex": "#FFFFFF",
        "secondary_color": "&H0000D7FF",
        "secondary_color_hex": "#FFD700",
        "outline_color": "&H00000000",
        "outline_color_hex": "#000000",
        "back_color": "&H80000000",
        "back_color_hex": "#00000080",
        "outline_width": 6.0,
        "shadow_depth": 3.0,
        "alignment": 2,
        "margin_l": 90,
        "margin_r": 90,
        "margin_v": 380,
        "spacing": 2.0,
        "border_style": 1,
        "karaoke_mode": "kf"
      },
      {
        "id": "PODCAST",
        "name": "Podcast",
        "description": "Refined conversational typography suited for interviews, storytelling, and long-form audio clips.",
        "font_family": "Roboto",
        "font_size": 72,
        "is_bold": true,
        "is_italic": false,
        "primary_color": "&H00F5F5F5",
        "primary_color_hex": "#F5F5F5",
        "secondary_color": "&H00FFC000",
        "secondary_color_hex": "#00C0FF",
        "outline_color": "&H001A1A1A",
        "outline_color_hex": "#1A1A1A",
        "back_color": "&H80000000",
        "back_color_hex": "#00000080",
        "outline_width": 3.5,
        "shadow_depth": 2.0,
        "alignment": 2,
        "margin_l": 110,
        "margin_r": 110,
        "margin_v": 300,
        "spacing": 1.0,
        "border_style": 1,
        "karaoke_mode": "k"
      },
      {
        "id": "CINEMATIC",
        "name": "Cinematic",
        "description": "Letterbox cinematic subtitle style with wider character tracking and elegant framing.",
        "font_family": "Georgia",
        "font_size": 64,
        "is_bold": false,
        "is_italic": false,
        "primary_color": "&H00EEEEEE",
        "primary_color_hex": "#EEEEEE",
        "secondary_color": "&H00D0D0D0",
        "secondary_color_hex": "#D0D0D0",
        "outline_color": "&H00000000",
        "outline_color_hex": "#000000",
        "back_color": "&HA0000000",
        "back_color_hex": "#000000A0",
        "outline_width": 2.5,
        "shadow_depth": 2.0,
        "alignment": 2,
        "margin_l": 120,
        "margin_r": 120,
        "margin_v": 240,
        "spacing": 3.0,
        "border_style": 1,
        "karaoke_mode": "none"
      }
    ],
    "default_preset": "KARAOKE_AMBER",
    "total": 6
  }
  ```

---

### 3.7 `GET /api/v1/subtitles/presets/{preset_id}`
Retrieves visual properties for a specific preset by case-insensitive identifier.

---

### 3.8 `GET /api/v1/subtitles/fonts`
Returns a sanitized list of installed local system fonts and curated subtitle fonts.
Query parameter: `refresh` (`boolean`, default: `false`) to force an in-memory registry rescan.

---

### 3.9 `POST /api/v1/subtitles/fonts/validate`
Validates whether a requested font family is installed on the host system and returns the effective fallback resolution.

- **Request Body:** `{"font_family": "Montserrat"}`
- **Response:**
  ```json
  {
    "font_family": "Montserrat",
    "is_available": false,
    "resolved_font": "Arial",
    "is_fallback": true,
    "fallback_chain": ["Montserrat", "Arial", "Segoe UI", "Tahoma", "DejaVu Sans", "sans-serif"]
  }
  ```

---

### 3.10 `GET /api/v1/clips/{clip_id}/subtitles/style`
Retrieves the active subtitle styling configuration for a clip, including resolved visual parameters, custom overrides, and font fallback indicators.

---

### 3.11 `PUT /api/v1/clips/{clip_id}/subtitles/style`
Updates the clip's subtitle preset and/or custom style overrides with bounds validation, and immediately recompiles the `.ass` document atomically.

---

### 3.12 `POST /api/v1/clips/{clip_id}/subtitles/style/reset`
Clears custom style overrides on the active subtitle track, restoring preset defaults, and recompiles the `.ass` document.

---

### 3.13 `POST /api/v1/clips/{clip_id}/subtitles/events`
Creates a new subtitle event in the clip's active track, distributes word timestamps, re-indexes sequence ordering, and stages ASS recompilation.

- **Request Body:**
  ```json
  {
    "start_ms": 1000,
    "end_ms": 3500,
    "text": "New caption line",
    "style_name": "Default"
  }
  ```
- **Validation:** $0 \le \text{start\_ms} < \text{end\_ms} \le \text{clip.duration\_ms}$, $\text{duration} \ge 50\text{ms}$, non-overlapping with existing events, non-empty text.
- **Response Status:** `201 Created` (Serialized `SubtitleTrackResponse`)

---

### 3.14 `PUT /api/v1/clips/{clip_id}/subtitles/events/{event_id}`
Updates the text, start time, end time, and/or word breakdown for an existing subtitle event owned by `{clip_id}`, validates non-overlap, and stages ASS recompilation.

- **Request Body:**
  ```json
  {
    "text": "Updated caption text",
    "start_ms": 1200,
    "end_ms": 3800
  }
  ```
- **Response Status:** `200 OK` (Serialized `SubtitleTrackResponse`)

---

### 3.15 `DELETE /api/v1/clips/{clip_id}/subtitles/events/{event_id}`
Deletes an event from the active subtitle track, deterministically re-indexes the remaining events ($0, 1, 2, \dots$), and stages ASS recompilation.

- **Response Status:** `200 OK` (Serialized `SubtitleTrackResponse`)

---

### 3.16 `POST /api/v1/clips/{clip_id}/subtitles/events/{event_id}/split`
Splits an existing event into two consecutive events at the specified split timestamp, preserving or proportionally interpolating word timings, and stages ASS recompilation.

- **Request Body:**
  ```json
  {
    "split_ms": 2500,
    "first_part_text": "First part of line",
    "second_part_text": "second part"
  }
  ```
- **Validation:** $\text{event.start\_ms} + 50 \le \text{split\_ms} \le \text{event.end\_ms} - 50$.
- **Response Status:** `200 OK` (Serialized `SubtitleTrackResponse`)

---

### 3.17 `POST /api/v1/clips/{clip_id}/subtitles/events/merge`
Merges two or more consecutive, adjacent subtitle events into a single consolidated event, concatenating text and preserving word timing arrays, and stages ASS recompilation.

- **Request Body:**
  ```json
  {
    "event_ids": ["ev-id-1", "ev-id-2"]
  }
  ```
- **Validation:** Unique event IDs (`422` if duplicates), all belonging to `{clip_id}` (`404` otherwise), strictly adjacent in sequence (`422` if non-adjacent).
- **Response Status:** `200 OK` (Serialized `SubtitleTrackResponse`)

---

### 3.18 `PUT /api/v1/clips/{clip_id}/subtitles/events/batch`
Updates multiple events or reconciles the full subtitle track (`replace_all: true`) within a single DB transaction + staged ASS write & compensatory rollback protocol.

- **Request Body:**
  ```json
  {
    "replace_all": true,
    "events": [
      { "id": "ev-1", "start_ms": 500, "end_ms": 2500, "text": "Batch text 1" },
      { "id": "ev-2", "start_ms": 2600, "end_ms": 5000, "text": "Batch text 2" }
    ]
  }
  ```
- **Validation:** Rejects duplicate event IDs (`422`), invalid bounds/overlaps (`422`), and unowned event IDs when `replace_all=false` (`404`). When `replace_all=true`, newly drafted IDs are inserted, existing events updated in place, and omitted events removed cleanly.
- **Response Status:** `200 OK` (Serialized `SubtitleTrackResponse`)

---

### 3.19 `DELETE /api/v1/clips/{clip_id}/subtitles`
Deletes the custom subtitle track and events for a clip, and removes the `.ass` file from `storage/subtitles/`.

- **Response Status:** `204 No Content`

---

### 3.20 `POST /api/v1/clips/{clip_id}/export` (Subtitle Burn-In Render — Phase 18.6)
Validates clip completion, active enabled track (`compile_status == "COMPILED"`), and `.ass` document integrity, then enqueues sequential FFmpeg `libass` subtitle burn-in via `JobQueueManager` and creates an `ExportJob` record.

- **Request Body (optional):** `{"force_cpu": false}`
- **Response Status:** `202 Accepted`
- **Related Export Lifecycle Endpoints:**
  - `POST /api/v1/exports` (`{"clip_id": ..., "force_cpu": false}`)
  - `GET /api/v1/exports` / `GET /api/v1/exports/{export_id}` (status + real progress + encoder + metrics)
  - `POST /api/v1/exports/{export_id}/cancel` (cancels queued or active FFmpeg burn-in)
  - `GET /api/v1/exports/{export_id}/stream` (HTTP 200 / 206 playback stream; `409 Conflict` until `COMPLETED`)
  - `GET /api/v1/exports/{export_id}/download` (MP4 download; `409 Conflict` until `COMPLETED`)

---

## 4. Error Handling Contracts

All endpoints return the standard Clipsly error envelope:

```json
{
  "error_code": "SUBTITLE_NOT_FOUND",
  "detail": "No subtitle track found for clip 'd4377c85-a326-4659-8d0a-e245b7529c6b'.",
  "error": {
    "clip_id": "d4377c85-a326-4659-8d0a-e245b7529c6b",
    "timestamp": "2026-11-24T03:30:00Z"
  }
}
```

### Standard Error Codes:
- `SUBTITLE_NOT_FOUND` (`404`): No subtitle track exists for the requested clip.
- `TRANSCRIPT_UNAVAILABLE` (`400`): Source video has not been transcribed yet.
- `INVALID_TIMING_BOUNDS` (`422`): Event `start_ms` >= `end_ms` or outside clip bounds.
- `ASS_COMPILATION_FAILED` (`500`): Generator encountered syntax or filesystem error writing `.ass`.
- `CONFLICT` (`409`): Clip not `COMPLETED`, subtitle track uncompiled (`compile_status != 'COMPILED'`), active render/job conflict, or stream/download requested before `COMPLETED`.
- `INVALID_FILE_FORMAT` (`400`): Source clip MP4 or compiled `.ass` document failed structural/FFprobe integrity validation.
- `INSUFFICIENT_STORAGE` (`507`): Local SSD free space below minimum burn-in render threshold.

---

## 5. V1.2 Multilingual Extensions (`9b101934f64c`)

- **`GET /api/v1/subtitles/languages`:** Returns `{languages: [...], default_language, total}` supporting `hinglish`, `english`, `hindi`, and `auto`.
- **Extended Subtitle DTOs:** `SubtitleTrackResponse` adds `language`, `source_language`, and `needs_review_count`; `SubtitleEventResponse` adds `original_text`, `needs_review`, and `review_reason`. `POST /api/v1/clips/{clip_id}/subtitles/generate` accepts optional `language` and preserves the active visual preset across language regeneration.
