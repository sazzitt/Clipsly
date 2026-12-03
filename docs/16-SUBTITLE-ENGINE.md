# Clipsly Phase 18 — Subtitle & Caption Engine Architecture

## 1. Executive Summary

The **Clipsly Subtitle & Caption Engine** transforms raw, word-level speech transcription data into animated, platform-ready captions burned into 1080x1920 vertical video clips. Built specifically for short-form video consumption (TikTok, YouTube Shorts, Instagram Reels), the engine delivers synchronized, word-by-word karaoke highlighting, customizable typographic styles, and intelligent caption formatting with millisecond accuracy.

In accordance with **ADR-002 (Sequential Execution & Resource Isolation)** and Clipsly's local hardware constraints (ASUS TUF A15, AMD Ryzen 7 7435HS, NVIDIA GeForce RTX 3050 4GB Laptop GPU, 16GB DDR5 RAM, Windows 11), the subtitle engine operates with **zero additional GPU VRAM allocation**. It reads existing word-level timestamps already persisted in the SQLite database by Faster-Whisper, generates Advanced SubStation Alpha (`.ass`) subtitle scripts in pure Python on CPU in under 50ms, and burns captions into video streams using FFmpeg's optimized `libass` rasterizer during final clip export.

---

## 2. High-Level System Architecture

```
+---------------------------------------------------------------------------------------------------+
|                                  PHASE 18 SUBTITLE ENGINE PIPELINE                                |
+---------------------------------------------------------------------------------------------------+
|                                                                                                   |
|  1. DATABASE TRANSCRIPT SOURCE                                                                    |
|     - transcripts (status = 'COMPLETED')                                                          |
|     - transcript_segments (start_ms, end_ms, text, words_json)                                    |
|                                       v                                                           |
|  2. TRANSCRIPT SYNCHRONIZATION SERVICE (sync_service.py)                                          |
|     - Intersects transcript words with clip bounds [clip.start_ms, clip.end_ms]                   |
|     - Normalizes absolute media timestamps into clip-relative timestamps:                         |
|         t_rel = t_abs - clip.start_ms                                                             |
|     - Handles boundary-straddling words and punctuation attachment                                |
|                                       v                                                           |
|  3. WORD-LEVEL TIMING & CHUNKING ENGINE (timing_engine.py)                                        |
|     - Missing timestamp interpolation (length-weighted distribution)                              |
|     - Pause boundary detection (breaks chunks on silences > 350ms)                                |
|     - Max words/line rules (2-5 words per caption chunk based on preset)                          |
|     - Overlap clamp and duration anomaly smoothing                                                |
|                                       v                                                           |
|  4. CAPTION STYLING & POSITIONING ENGINE (styling_engine.py)                                      |
|     - Preset loader (Minimal, Modern, Bold, Karaoke Amber, Podcast, Cinematic)                   |
|     - Translates RGB/Hex to ASS &HAABBGGRR color notation                                         |
|     - Computes 1080x1920 vertical placement, margins, safe zones, and font scaling                |
|                                       v                                                           |
|  5. ASS SUBTITLE GENERATOR (ass_generator.py)                                                     |
|     - Constructs canonical ASS v4.00+ document ([Script Info], [V4+ Styles], [Events])            |
|     - Injects \k, \kf, or \K centisecond karaoke tags into dialogue events                        |
|     - Escapes special characters, escapes Windows paths, and outputs UTF-8 .ass file              |
|                                       v                                                           |
|  6. INTERACTIVE CLIENT-SIDE PREVIEW (StudioPage / Web-ASS)                                        |
|     - Studio canvas renders real-time HTML/CSS subtitle overlay synced to HTML5 video             |
|     - In-place text editing and style tuning without video re-rendering                           |
|                                       v                                                           |
|  7. FFMPEG BURN-IN SERVICE (burn_service.py)                                                      |
|     - Assembled into sequential JobQueueManager                                                   |
|     - FFmpeg libass filter: -vf "ass='path_escaped.ass'" or subtitles filter                      |
|     - Real-time progress monitoring via pipe:1                                                    |
|     - Atomic replacement to storage/exports/{clip_id}.mp4                                         |
+---------------------------------------------------------------------------------------------------+
```

---

## 3. Subsystem Modules and Responsibilities

The Subtitle & Caption Engine is structured into isolated, testable services under `backend/app/services/subtitles/`:

### 3.1 `sync_service.py` (Transcript Synchronization Service)
- **Role:** Extracts and filters speech segments from SQLite for the specific clip time window.
- **Inputs:** `video_id`, `clip_start_ms`, `clip_end_ms`.
- **Logic:**
  1. Retrieves all `TranscriptSegment` rows where `start_ms < clip_end_ms` AND `end_ms > clip_start_ms`.
  2. Parses `words_json` for each segment.
  3. Excludes words completely outside `[clip_start_ms, clip_end_ms]`.
  4. Trims boundary-crossing words so their start or end aligns with clip edges.
  5. Remaps all timestamps from absolute video timeline to clip-relative timeline ($0\text{ms} \dots \text{duration\_ms}$).

### 3.2 `timing_engine.py` (Word-Level Timing & Chunking Engine)
- **Role:** Normalizes timestamps, resolves missing word data, and groups words into readable caption bursts.
- **Key Algorithms:**
  - **Missing Timestamp Interpolation:** If `words_json` is empty or missing, interpolates word intervals proportional to character lengths within the segment interval.
  - **Chunk Partitioning:** Groups words into 1–5 word chunks according to the active preset's `max_words_per_line` and `max_chars_per_line`.
  - **Pause Splitting:** Forces a new caption chunk whenever inter-word silence $\Delta t \ge 350\text{ms}$.
  - **Timestamp Clamping:** Enforces strictly monotonic timestamps ($w_{i+1}.\text{start} \ge w_{i}.\text{end}$) and minimum word duration ($50\text{ms}$).

### 3.3 `styling_engine.py` (Caption Styling & Positioning Engine)
- **Role:** Maps high-level styling configurations and preset templates to ASS Style declarations and layout coordinates.
- **Key Functions:**
  - Converts CSS/Hex colors (`#RRGGBB`, `#RRGGBBAA`) into ASS BGR format (`&HAABBGGRR`).
  - Calculates margins and safe zones for 1080x1920 vertical video, avoiding UI clutter from TikTok/Reels controls.
  - Generates ASS `[V4+ Styles]` definition blocks with font family, size, outlines, shadows, and alignments.

### 3.4 `ass_generator.py` (ASS Subtitle Generator)
- **Role:** Synthesizes the final Advanced SubStation Alpha (`.ass`) document string and writes it to disk.
- **Key Functions:**
  - Emits canonical headers: `ScriptType: v4.00+`, `PlayResX: 1080`, `PlayResY: 1920`.
  - Formats dialogue lines: `Dialogue: 0,H:MM:SS.cs,H:MM:SS.cs,StyleName,,0,0,0,,Text`.
  - Constructs karaoke tags: `{\kf<duration_cs>}Word ` with centisecond precision.
  - Sanitizes curly braces, backslashes, and line breaks to prevent parser breakage.

### 3.5 `burn_service.py` (FFmpeg Subtitle Burn-In Service)
- **Role:** Executes the FFmpeg subprocess that burns compiled `.ass` subtitles permanently into the MP4 video.
- **Key Functions:**
  - Constructs safe FFmpeg command arguments utilizing `-vf "ass='<escaped_path>'"` or `subtitles` filter.
  - Escapes Windows file paths (drive colons and backslashes) for FFmpeg filtergraphs.
  - Discovers local font directories (`C:\Windows\Fonts` and local application font bundles).
  - Integrates with `JobQueueManager` for cooperative job cancellation, progress tracking, and atomic file replacement.

---

## 4. End-to-End Execution Lifecycle

```
User in Studio UI / API Request
   |
   +--> POST /api/v1/clips/{clip_id}/subtitles/generate
         |
         +--> Retrieve Clip & Active Transcript from SQLite
         |
         +--> sync_service.sync_words_to_clip(clip, segments)
         |     [Extracts words, shifts t_rel = t_abs - clip.start_ms]
         |
         +--> timing_engine.build_caption_chunks(words, preset_config)
         |     [Breaks text into 2-5 word lines with pause awareness]
         |
         +--> styling_engine.resolve_style(clip.preset, overrides)
         |     [Generates ASS styles, colors, positioning]
         |
         +--> ass_generator.generate_ass_file(chunks, style, output_path)
         |     [Writes storage/subtitles/{clip_id}.ass]
         |
         +--> Save subtitle_track & subtitle_events to DB
         |
         +--> Return HTTP 200 / 201 with track metadata
```

When the user triggers a final export or preview render:

```
Export Triggered
   |
   +--> POST /api/v1/clips/{clip_id}/export (or studio burn action)
         |
         +--> Check that .ass file exists in storage/subtitles/
         |
         +--> Queue burn job in JobQueueManager
         |
         +--> burn_service.execute_burn(clip, ass_path, output_path)
         |     [FFmpeg runs on CPU libass + NVENC/libx264 video encoding]
         |     [Monitors progress pipe:1, reports percent]
         |
         +--> Validate output with FFprobe (resolution, duration, streams)
         |
         +--> Atomically replace storage/exports/{clip_id}.mp4
         |
         +--> Update database status to COMPLETED
```

---

## 5. Subtitle Synchronization Strategy

### 5.1 Timestamp Normalization & Boundaries
Let a video clip have start boundary $T_{\text{start}}$ and end boundary $T_{\text{end}}$ in milliseconds.
The clip duration is:
$$D = T_{\text{end}} - T_{\text{start}}$$

For every transcript word $w$ with absolute speech interval $[w.t_0, w.t_1]$:
1. **Inclusion Condition:** The word is retained if and only if:
   $$w.t_1 > T_{\text{start}} \quad \text{and} \quad w.t_0 < T_{\text{end}}$$
2. **Boundary Trimming:**
   $$t_{0,\text{rel}} = \max(0, w.t_0 - T_{\text{start}})$$
   $$t_{1,\text{rel}} = \min(D, w.t_1 - T_{\text{start}})$$
3. **Word Centisecond Duration for Karaoke:**
   $$\Delta t_{\text{cs}} = \max\left(1, \operatorname{round}\left(\frac{t_{1,\text{rel}} - t_{0,\text{rel}}}{10}\right)\right)$$

### 5.2 Missing Word Timestamps Handling (Duration-Safe Interpolation)
If a transcript segment contains text but lacks word-level timestamps (e.g. Faster-Whisper produced segment-level timestamps without word alignments or fallback speech models were used):
1. The segment text is split into tokens: $W = [w_1, w_2, \dots, w_k]$ ($k \ge 1$).
2. Let $L_i = \max(1, \operatorname{len}(w_i))$ be the character length of word $w_i$.
3. Total character weight: $L_{\text{total}} = \sum_{i=1}^k L_i$.
4. Segment duration: $D_{\text{seg}} = \text{seg.end\_ms} - \text{seg.start\_ms}$.
5. **Duration-Safe Constraint Rule:** To prevent total duration from ever exceeding $D_{\text{seg}}$, the engine **must not** blindly enforce an arbitrary minimum (such as $60\text{ms}$) that would inflate short segments beyond their actual duration.
6. Proportional allocation with remainder distribution:
   $$\text{base\_dur}_i = \left\lfloor D_{\text{seg}} \times \frac{L_i}{L_{\text{total}}} \right\rfloor$$
   If $D_{\text{seg}} \ge k$, enforce $\text{dur}_i \ge 1\text{ms}$. The integer division remainder $R = D_{\text{seg}} - \sum \text{base\_dur}_i$ is distributed $+1\text{ms}$ at a time across the longest tokens until $\sum_{i=1}^k \text{dur}_i = D_{\text{seg}}$ exactly.
7. Synthetic start and end times are mapped sequentially within $[\text{seg.start\_ms}, \text{seg.end\_ms}]$:
   $$t_{0,i} = \text{seg.start\_ms} + \sum_{j=1}^{i-1} \text{dur}_j$$
   $$t_{1,i} = t_{0,i} + \text{dur}_i$$
   This guarantees:
   - Strictly monotonic non-overlapping intervals ($t_{0, i+1} = t_{1, i}$).
   - Boundary containment: $t_{0, 1} = \text{seg.start\_ms}$ and $t_{1, k} = \text{seg.end\_ms}$.
   - Zero duration overflow regardless of token count or segment duration.

---

## 6. Safe Mobile UI Zone Positioning

Short-form platforms overlay interactive UI elements on vertical 1080x1920 videos. Subtitles placed inside overlay areas suffer severe legibility degradation.

```
+-----------------------------------------+ 0px (Top)
|  [ TOP SAFE ZONE: 0 - 240px ]           |  Avoid: Platform header, search bar,
|                                         |         device camera notch
+-----------------------------------------+ 240px
|                                         |
|                                         |
|  [ OPTIMAL CONTENT & TITLE ZONE ]       |
|                                         |
|                                         |
|  [ MIDDLE CAPTION POSITION ]            |  Y = 960px (Center)
|                                         |
|                                         |
|  [ OPTIMAL BOTTOM CAPTION ZONE ]        |  Y = 1350px - 1550px
|                                         |  MarginV = 370px - 450px from bottom
+-----------------------------------------+ 1600px
|  [ BOTTOM OVERLAY DANGER ZONE ]         |  Avoid: Author name, sound title,
|  1600px - 1920px                        |         captions, engagement buttons
+-----------------------------------------+ 1920px (Bottom)
```

- **Bottom Alignment (`Alignment=2`):** `MarginV = 380px` (positions captions directly above platform description text).
- **Middle Alignment (`Alignment=5`):** `MarginV = 0px` (centered at Y = 960px, popular for podcast clips).
- **Top Alignment (`Alignment=8`):** `MarginV = 280px` (below header elements, used when video bottom features critical screen graphics).

---

## 7. Architectural Decisions (ADRs)

### ADR-018-01: Native ASS File Generation Over SRT/VTT
- **Context:** Mobile short-form videos require word-by-word karaoke animations, explicit font sizing, custom outline strokes, and exact pixel positioning on 1080x1920 canvases.
- **Decision:** Use Advanced SubStation Alpha (`.ass` v4.00+) as the primary internal subtitle format.
- **Rationale:** SRT lacks styling, animation, and positioning tags. WebVTT has inconsistent player support and lacks native `\k` karaoke tags. ASS is universally supported by FFmpeg's `libass` filter with microsecond rendering speed and precise typographic control.

- **CPU Performance Targets (Architectural Estimates — Unverified until runtime benchmarking):**
  - ASS subtitle generation is designed to run purely in Python on the AMD Ryzen 7 7435HS CPU.
  - The design target for compiling a 60-second clip's ASS script is estimated at $< 50\text{ms}$ CPU time and $< 10\text{MB}$ host RAM (subject to verification in Phase 18 runtime benchmarks).
  - No Whisper models are re-loaded into the RTX 3050's 4GB VRAM.
- **Canonical Documentation Policy:**
  - The root `docs/` directory of the project is the **sole canonical documentation repository**.
  - Duplicate, divergent, or secondary copies of documentation files must not be maintained.

---

## 8. Architectural Decisions (ADRs)

### ADR-018-03: Two-Tier Subtitle Storage (Database + Filesystem)
- **Context:** Users need fast subtitle editing in Studio, while FFmpeg requires physical files on disk for video burning.
- **Decision:** Persist structured subtitle events in the database (`subtitle_tracks` and `subtitle_events`), and compile on-demand to physical `.ass` files in `storage/subtitles/{clip_id}.ass`.
- **Rationale:** Storing events in SQLite allows word-level corrections and style updates without re-parsing raw text, while generating `.ass` files gives FFmpeg clean disk assets.

---

## 9. Interactive Subtitle Timeline & Live Preview Workstation (Phase 18.5 / 18.5.1)

### 9.1 Workstation Architecture

Phase 18.5 transforms Clipsly Studio into an interactive video caption workstation:

1. **Synchronized 9:16 Video Player & Live DOM Overlay (`SubtitleLiveOverlay.tsx`):**
   - Mounts `SubtitleLiveOverlay` directly over the HTML5 `<video>` canvas with scale factor $S = \text{containerWidth} / 1080$.
   - Active playback timing uses a `requestAnimationFrame` clock active **only while `isPlaying === true`** (and cancelled immediately on pause, end, or unmount), supplemented by `seeking`, `seeked`, and `timeupdate` events when scrubbing or paused.
   - Supported karaoke rendering modes:
     - `kf`: Smooth progressive sweep across the active word using CSS `background-image: linear-gradient(...)`, `background-clip: text`, `-webkit-text-fill-color: transparent`, and `paint-order: stroke fill` outline stroke without shadow bleed.
     - `k`: Instant step highlight when playhead crosses word start boundary.
     - `none`: Static text styled with preset typography and 8-way outline text-shadow.

2. **Interactive Subtitle Timeline (`SubtitleTimeline.tsx`):**
   - Millisecond-accurate horizontal timeline with dynamic ruler tick marks (1s / 2s / 5s) and zoom controls ($100\%$ to $600\%$).
   - Click-to-seek and drag-scrub playhead marker synchronized to `video.currentTime * 1000`.
   - Event blocks with whole-block move and left/right resize handles enforcing neighbor non-overlap collision clamping, clip boundaries ($[0, \text{duration\_ms}]$), and minimum duration ($\ge 50\text{ms}$).
   - Drag/resize previews update at frame rate without polluting the undo stack; one undo snapshot is pushed on drag completion (`mouseup`).
   - Direct "Split at Playhead" action when playhead intersects the selected event with $\ge 50\text{ms}$ margin on each side.

3. **Dedicated Subtitle Event Editor (`SubtitleEventEditor.tsx`):**
   - Millisecond start/end editors with free-typing input buffers, neighbor-overlap validation, and "Set @ Playhead" shortcuts.
   - Direct caption text editing with real-time length-weighted word interpolation (`interpolateWordsForText`).
   - Local draft Create, Split, Merge Next, and Delete actions with bounded 30-snapshot undo/redo history (`Ctrl+Z` / `Ctrl+Y`) and toolbar access preserved even in the empty selection state.
   - Dirty-state tracking compares normalized draft events against the last saved track snapshot, automatically clearing `Unsaved` if all changes are undone.

### 9.2 Backend Consistency & Staged-Write Protocol (`event_service.py`)

Because SQLite and the Windows NTFS filesystem do not share a two-phase distributed lock, true cross-resource XA atomicity across database and disk is not achievable. All subtitle mutations therefore enforce strict non-overlap and boundary validation followed by a staged-write + rollback/compensatory recovery protocol:

1. **Pre-Validation & Flush:** Validate timing bounds ($\ge 50\text{ms}$), clip containment, duplicate IDs, adjacency (for merge), and non-overlapping intervals, then call `session.flush()` inside an uncommitted transaction.
2. **In-Memory ASS Compilation:** Compile the `.ass` script in memory via `generate_ass_document(track)`. Any failure rolls back the DB transaction immediately before touching disk.
3. **Scratch File Staging:** Write and `os.fsync()` the UTF-8 content to a unique temporary file (`stage_ass_temp_file`). Any I/O error unlinks the scratch file and rolls back the DB transaction.
4. **Atomic Replacement & Compensatory Rollback:** Snapshot existing destination `.ass` content, atomically replace the destination via `os.replace` (`commit_staged_ass_file`), and commit the DB transaction (`compile_status='COMPILED'`). If `os.replace` fails, DB rolls back cleanly leaving both DB and disk untouched. If `session.commit()` fails after replacement, DB rolls back and compensatory disk recovery restores the snapshotted `.ass` content (or deletes a newly created file).
5. **Immutable Transcripts:** Source `transcripts` and `transcript_segments` remain strictly read-only.

---

## 10. FFmpeg/libass Subtitle Burn-In & Render Integration (Phase 18.6)

### 10.1 Burn-In Pipeline Architecture (`burn_service.py`)

Phase 18.6 completes Stage 7 by taking an already generated completed vertical clip MP4 (`storage/clips/{clip_id}.mp4`) and its compiled `.ass` document (`storage/subtitles/{clip_id}.ass`) and burning captions permanently via FFmpeg `libass`:

1. **Prerequisite Validation (`validate_burn_in_prerequisites`):**
   - Verifies `Clip` exists, has `status='COMPLETED'`, has a non-empty MP4 residing within `storage/`, and passes FFprobe stream checks (capturing `width`, `height`, `fps`, `duration_seconds`, and `audio_codec`).
   - Verifies an active, enabled `SubtitleTrack` exists with `compile_status='COMPILED'`, and that the `.ass` file on disk passes `validate_ass_document`.
   - Enforces free disk space threshold (`>= 500 MB`) in both `storage/exports/` and `storage/temp/`.
2. **Sequential Queue & Dual Record Tracking (`SUBTITLE_BURN_IN`):**
   - Creates both an `ExportJob` (`QUEUED -> RENDERING -> COMPLETED | FAILED | CANCELLED`) and a linked `ProcessingJob` (`job_type='SUBTITLE_BURN_IN'`) submitted through `JobQueueManager` (`ADR-001` / `ADR-002`) so video encoding executes sequentially without competing heavy GPU/CPU tasks.
3. **Runtime Encoder Detection (`select_burn_in_encoder`):**
   - Probes `h264_nvenc` at runtime via `check_nvenc_hardware_support()`. On this workstation (NVIDIA driver NVENC API `13.0` vs FFmpeg `9.0.2` requiring NVENC API `13.1`), `h264_nvenc` probe returns `False`, and Clipsly deterministically selects CPU `libx264` (`-preset fast -pix_fmt yuv420p`) without retry loops. The resolved encoder is persisted in `export_jobs.encoder`.
4. **Windows FFmpeg Filter Path Escaping (`escape_ffmpeg_filter_path`):**
   - Converts resolved `.ass` paths to POSIX slashes and applies two-level unquoted FFmpeg `ass=filename=...` escaping (`:` $\to$ `\\:`, `'` $\to$ `\\\'`, spaces/brackets/commas/semicolons/equals escaped) for `asyncio.create_subprocess_exec` execution without shell interpolation.
5. **Real Progress & Clean Cancellation:**
   - Parses FFmpeg `-progress pipe:1` `out_time_us=` values into `[0.0, 99.0]` (reserving `100.0` strictly for post-validation commit).
   - Supports cancelling both queued and actively rendering jobs via `POST /api/v1/exports/{export_id}/cancel` and `POST /api/v1/jobs/{job_id}/cancel`, terminating active FFmpeg processes cleanly and removing `.tmp.mp4` scratch files.
6. **FFprobe Verification & Non-Overwriting Promotion:**
   - Renders into `storage/temp/{export_id}.tmp.mp4`, validates container/streams, `width x height`, `duration_seconds` tolerance ($\le 0.5\text{s}$), and audio preservation (when source had audio) via `validate_burned_export_output`.
   - Atomically promotes validated output to `storage/exports/{export_id}.mp4` (`_atomic_promote_file`), preserving both source clips and prior exports.

### 10.2 Measured Host Verification Benchmark vs Architectural Estimates

- **Measured (Phase 18.6 Live E2E Run on ASUS TUF A15, FFmpeg `9.0.2`, CPU `libx264` fallback):**
  - Source clip `d4377c85-a326-4659-8d0a-e245b7529c6b` (`1080x1920`, `30 fps`, `14.700s` video + `14.680s` mono 48kHz AAC audio) rendered with 10 karaoke `\kf` subtitle events in **5.24s** wall time, producing `2,468,404` bytes (`~2.4 MB`) at `14.700s` exact duration (`0.000s` drift).
  - Phase 18.6.1 Re-Verification (`e044499e-a7c4-4021-a463-99f23cab6ec7` `MINIMAL` static preset `1080x1920` in **4.45s**, `1,536,922` bytes; `d4377c85` `KARAOKE_AMBER` in **5.01s**, `2,468,404` bytes).
- **Architectural Estimates (Section 6):** Remain unmeasured planning targets for hardware configurations where `h264_nvenc` driver API matches FFmpeg requirements.

### 10.3 Persistence Boundaries, Cancellation Point-of-No-Return & Startup Reconciliation (Phase 18.6.1)

Because SQLite and the Windows NTFS filesystem do **not** share a distributed transaction lock, FFmpeg promotion and database persistence are coordinated via staged writes, commit-boundary locking, and startup reconciliation:

1. **Pre-Promotion Cancellability:** Cancellation is permitted while `QUEUED`, immediately after dequeue, during active FFmpeg execution, and during FFprobe output validation (before promotion lock entry). Bidirectional `processing_job_id <-> export_id` mapping is registered before queue submission so cancelling via either `/api/v1/exports/{id}/cancel` or `/api/v1/jobs/{id}/cancel` transitions both records cleanly to `CANCELLED` and removes temp files without deleting source clips.
2. **Promotion Point-of-No-Return (`_get_export_lifecycle_lock`):** Once FFprobe validation passes, the worker enters a per-export asyncio lock, verifies fresh DB/cancellation state, executes `_atomic_promote_file`, and commits both `ExportJob` and `ProcessingJob` `COMPLETED` inside one SQLite transaction (with brief transient lock retries). Concurrent cancellation waits on the lock, rolls back its read transaction to observe a fresh WAL snapshot, and rejects cleanly with `409 Conflict` if `COMPLETED`—preventing `CANCELLED` from overwriting a valid export or `COMPLETED` from overwriting `CANCELLED`.
3. **Post-Promotion Commit Failure & Startup Reconciliation (`reconcile_incomplete_exports`):** If final SQLite persistence fails after promoting `storage/exports/{id}.mp4`, the validated file is preserved and recorded honestly (`FAILED` with `Post-promotion persistence error:` prefix or leftover `RENDERING`). On startup inside `lifespan`, `reconcile_incomplete_exports` purges `storage/temp/*.tmp.mp4` and `storage/exports/*.staging.mp4`, probes any incomplete export whose final MP4 exists in `storage/exports/` via FFprobe, and either promotes valid files cleanly to `COMPLETED` or discards invalid partials (`ExportJob -> FAILED`, `ProcessingJob -> INTERRUPTED`).
4. **Strict Security & Path Containment:** `resolve_export_disk_path` constrains export streaming, download, serialization (`file_exists`), and `DELETE /exports/{id}?delete_file=true` exclusively to `settings.EXPORT_DIR` (never allowing export deletion to touch `storage/clips/` or `data/`). API error messages strip local workstation/user prefixes (`redact_host_paths`).
5. **Clip Media Sync Guard & Final Preview Distinction (Phase 19):** `validate_burn_in_prerequisites` rejects export requests (`409 Conflict`) when saved `start_ms`, `end_ms`, or `conversion_mode` differ from the clip's last rendered baseline (`rendered_start_ms`, `rendered_end_ms`, `rendered_conversion_mode`). In Studio UI, `Live Editor Preview` renders DOM `SubtitleLiveOverlay` over `/api/v1/clips/{id}/stream`, while `Final Rendered Preview` streams the validated MP4 from `/api/v1/exports/{exportId}/stream` with DOM overlay disabled to guarantee zero duplicate subtitles.

---

## 11. V1.2 Hinglish & Multilingual Subtitle Engine

- **Default Language (`hinglish`):** System defaults (`DEFAULT_SUBTITLE_LANGUAGE = "hinglish"`, `subtitle.default_language = "hinglish"`) produce natural Roman Hindi for spoken Hindi while leaving English speech/loanwords intact (`transliteration.py`). Supported modes: `hinglish`, `english`, `hindi` (Devanagari Unicode), and `auto`.
- **Source Truth & Timestamp Lock:** Whisper always runs with explicit `task="transcribe"`; original transcript text is retained in `subtitle_events.original_text` alongside immutable `Transcript`/`TranscriptSegment` records, and word `start_ms`/`end_ms` timings remain untouched across language transforms and aligned manual edits.
- **Script Anomaly & Review Guard:** Unexpected CJK/Arabic script drift triggers secondary language re-probing in `transcription.py`, and remaining unverified or non-requested-script segments flag `needs_review=True` + `review_reason` rather than inventing translations.
- **Devanagari HarfBuzz/Libass Shaping:** `font_manager.py` resolves `Nirmala UI` cleanly from Windows multi-face registry keys (`" & "` splitting), and `ass_generator.py` forces `Spacing=0.0` whenever Devanagari glyphs are present so HarfBuzz renders conjuncts (`प्रोजेक्ट`, `करेंगे`) and matras crisply without dotted circles.




