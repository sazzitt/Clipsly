# Authentication & Security Architecture

**Project Name:** AI Video Clipper (Working Title: Clipsly)  
**Document Version:** 1.0.0  
**Status:** IMPLEMENTED & VERIFIED (Phase 20 — Localhost Single-User Workstation Audit)  
**Author:** Security Architect & Systems Engineer  

---

## 1. Purpose of this Document

This document defines the security posture, threat model, data privacy boundaries, and defensive programming practices for the AI Video Clipper application.

Even though this is a single-user, local-first application with no public cloud accounts or payment processing, running local web servers and invoking system-level media tools (such as FFmpeg) introduces specific security vectors—including path traversal, command injection, and unintended local network exposure—that require rigorous mitigation.

---

## 2. Security Threat Model & Defense Strategy

```
┌─────────────────────────────────────────────────────────────┐
│                 Threat Model & Mitigations                  │
├──────────────────────────────┬──────────────────────────────┤
│ Potential Threat Vector      │ Engineered Mitigation        │
├──────────────────────────────┼──────────────────────────────┤
│ Path Traversal (Arbitrary    │ Strict UUID filename mapping │
│ File Overwrite / Read)       │ and regex path sanitization  │
├──────────────────────────────┼──────────────────────────────┤
│ Command Injection via FFmpeg │ Parameterized argument lists;│
│ / Subprocess Execution       │ strictly no `shell=True`     │
├──────────────────────────────┼──────────────────────────────┤
│ Unauthorized Local Network   │ Explicit loopback binding    │
│ Access (LAN devices)         │ to `127.0.0.1` (never 0.0.0.0)│
├──────────────────────────────┼──────────────────────────────┤
│ Cross-Origin Request Abuse   │ Strict CORS origins locked to│
│ (Malicious browser tabs)     │ localhost ports              │
├──────────────────────────────┼──────────────────────────────┤
│ Media / Data Exfiltration    │ Air-gapped zero telemetry;   │
│                              │ no outbound analytics calls  │
└──────────────────────────────┴──────────────────────────────┘
```

---

## 3. Core Defensive Controls

### 3.1 Network Binding & Loopback Isolation
The FastAPI backend server and Vite development server bind exclusively to `127.0.0.1` (loopback). Binding to `0.0.0.0` is strictly prohibited, ensuring other devices on the same Wi-Fi/LAN network cannot access the video studio or view uploaded media.

### 3.2 Path Traversal & File Upload Sanitization
When a user uploads a video:
1. The original filename is stripped of all directory separators (`/`, `\`), control characters, and non-ASCII glyphs using regex `re.sub(r'[^a-zA-Z0-9_\-\.]', '', raw_filename)`.
2. A cryptographically random UUIDv4 is prepended to ensure uniqueness (e.g., `a7c1b82e-9d04-4f2b-8a5f_my_podcast.mp4`).
3. Files are stored strictly within the validated `/storage/uploads/` directory; attempts to pass `../` trigger immediate 400 Bad Request responses.

### 3.3 Subprocess Command Injection Prevention
When invoking FFmpeg or FFprobe:
- Commands are passed strictly as structured argument arrays: `['ffmpeg', '-i', str(input_path), ...]`.
- Use of `shell=True` in Python `subprocess` or `asyncio.subprocess` is **strictly forbidden**, eliminating shell escape and injection exploits.

### 3.4 Single-User Scope & Authentication Policy
Because this is a personal desktop application operating on a secure local laptop:
- User authentication (passwords, JWTs, OAuth) is explicitly **out of scope**.
- Adding login barriers to a local tool adds friction without meaningful security value.
- Security relies on OS-level user account isolation.

### 3.5 Upload Streaming Security & Scratch Space Isolation (Phase 12)
- **Bounded Buffer Streaming:** Incoming multipart payloads stream in discrete 1MB chunks (`UploadFile.read(1024 * 1024)`), enforcing a strict 10GB ceiling and avoiding RAM exhaustion on the 16GB laptop.
- **Path Confinement Verification:** Before relocating scratch files to `storage/uploads/`, the backend resolves the path using Python `Path.resolve()` and explicitly validates `resolved_path.is_relative_to(settings.STORAGE_DIR.resolve())`. Any traversal deviation aborts with a security exception.
- **Incremental SHA-256 Checksum:** Calculated on the fly during streaming without re-reading the multi-gigabyte file from disk.
- **Deterministic Cleanup:** All scratch files in `storage/temp/` are unlinked in a `try...finally` block upon error, timeout, or client disconnect, preventing disk clutter.

### 3.6 Host Filesystem Path Privacy & Zero-Orphan Guarantees
- **Filesystem Path Privacy:** Internal host paths (such as `C:\Users\...\storage\uploads\...`) are strictly withheld from all public API endpoints (`POST /api/v1/videos/upload`, `GET /api/v1/videos/{video_id}`). Only high-level privacy-safe storage labels (e.g. `Local SSD Storage`) and boolean verification flags (`file_exists: true`) are returned to frontend components. Internal absolute/relative paths remain quarantined to backend database storage and ffmpeg workers.
- **Zero Orphan Guarantee on Failure:** If a database transaction error or disk error occurs after moving a video to `storage/uploads/`, the ingestion pipeline rolls back the database transaction and unlinks the newly relocated file, guaranteeing zero orphaned persistent files and zero dirty database records.

---

### 3.7 Phase 20 Hardening Controls (`clips.py` & `middleware/security.py`)
- **`LocalhostSecurityMiddleware`:** Rejects requests with non-loopback `Host` / client IP headers before routing.
- **Public Path Privacy & Error Redaction on Clips:** `backend/app/api/v1/clips.py` formats `output_path` and `ass_file_path` as workspace-relative POSIX paths (or basename outside workspace) via `_format_public_storage_path`, strips host paths from persisted/returned `error_message` using `redact_host_paths`, and sanitizes download slugs via `sanitize_filename_slug`.
- **Deletion Confinement:** `delete_clip` validates `resolved_path.is_relative_to(settings.STORAGE_DIR.resolve())` before removing rendered media or `.ass` subtitle files.

---

## 4. Verified Scope Boundaries & Remaining Limitations

- **Single-User Local Desktop Model:** User accounts, passwords, and JWT authentication remain intentionally excluded (`127.0.0.1` loopback binding only).
- **Development Default `DEBUG=True`:** FastAPI Swagger `/docs` and ReDoc endpoints remain accessible on localhost in default dev settings; set `DEBUG=False` for hardened headless execution.
- **CORS Loopback Policy:** CORS restricts origins strictly to localhost/loopback dev origins while permitting standard methods and headers (`allow_methods=["*"]`, `allow_headers=["*"]`).

---

## 5. Current Status & Next Steps

- **Status:** IMPLEMENTED & VERIFIED (Phase 20 Final Security Audit Complete).
- **Verification Coverage:** Host path redaction, storage confinement on clip deletion, filename slug sanitization, shell-free subprocess execution, and localhost middleware verified in automated backend tests (`test_phase20_audit.py`).

---

## 6. V1.2 Social OAuth Token & Publishing Security (`services/publishing/token_crypto.py`)

- **No Password Storage:** External social connections rely strictly on official OAuth 2.0 authorization code + PKCE (`oauth_state_tokens` CSRF state validated single-use with 15-minute expiry). Account passwords and browser automation are prohibited.
- **Authenticated Encryption at Rest:** OAuth refresh tokens, access tokens, and stored OAuth client secrets are encrypted at rest in SQLite using `HMAC-SHA256 + SHA256-CTR` (`token_crypto.encrypt_secret` / `decrypt_secret`, keyed via `OAUTH_ENCRYPTION_KEY` or persistent `data/.oauth_master_key`). Tampered payloads fail MAC verification cleanly.
- **Zero Secret Leakage:** `serialize_social_account` never emits ciphertext or decrypted tokens; `redact_secrets` strips `Bearer ...`, `ya29.*`, `1//*`, `EAAG*`, `IGQV*`, query secrets, and known keys prior to logging or DB error storage.
- **Explicit Consent for Temporary Instagram Media Hosting:** Temporary public URL tokens (`/api/v1/publishing/temp-media/{token}`) remain disabled unless both `temp_media_host_consent=True` and an `https://` `temp_media_base_url` are explicitly configured, expire after 30 minutes, and are immediately revoked in `finally` blocks and on server startup (`reconcile_interrupted_publish_jobs`).
- **Mandatory Disclaimer & Rights Safety:** Mandatory disclaimers and source ownership/clearance checklists are informational workflow protections only and do not establish fair use, grant third-party rights, or immunize uploads against platform copyright claims or strikes.
