"""FFmpeg libass subtitle burn-in and rendered export verification pipeline.

Takes an already generated completed vertical clip MP4 and its persisted compiled
ASS subtitle document, renders burned-in subtitles into a temporary file, probes the
output with FFprobe, and atomically promotes the verified MP4 into storage/exports/.
"""

import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import logging
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any, AsyncGenerator, Dict, List, Optional, Set, Tuple
import uuid

from fastapi import Request, Response, status
from fastapi.responses import StreamingResponse

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.core.exceptions import (
    AppException,
    ConflictError,
    InsufficientStorageError,
    InvalidFileFormatError,
    NotFoundError,
    ValidationError,
)
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.services.clip_generation.nvenc import (
    check_nvenc_hardware_support,
    get_video_encoder_args,
)
from backend.app.services.clip_generation.validator import (
    ClipProbeResult,
    validate_clip_output,
)
from backend.app.services.queue import job_queue
from backend.app.services.subtitles.ass_generator import (
    AssDocumentError,
    validate_ass_document,
)
from backend.app.services.subtitles.ass_storage import (
    get_ass_file_path,
    validate_clip_id,
)
from backend.app.services.subtitles.sync_service import get_active_subtitle_track_for_clip

logger = logging.getLogger("clipsly.subtitles.burn_service")

JOB_TYPE_SUBTITLE_BURN_IN = "SUBTITLE_BURN_IN"
MIN_REQUIRED_FREE_SPACE_BYTES = 500 * 1024 * 1024  # 500 MB free space safety threshold
DEFAULT_DURATION_TOLERANCE_SECONDS = 0.5
TERMINAL_EXPORT_STATUSES = ("COMPLETED", "FAILED", "CANCELLED")
ACTIVE_EXPORT_STATUSES = ("QUEUED", "RENDERING")
POST_PROMOTION_DB_FAILURE_PREFIX = "Post-promotion persistence error:"
RANGE_HEADER_PATTERN = re.compile(r"^\d*-\d*$")

# Process & cancellation tracking registries (keyed by export_id unless noted)
_active_burn_processes: Dict[str, asyncio.subprocess.Process] = {}
_active_proc_job_to_export: Dict[str, str] = {}
_active_export_to_proc_job: Dict[str, str] = {}
_active_burn_temp_files: Dict[str, Path] = {}
_cancelled_export_ids: Set[str] = set()
_cancelled_proc_job_ids: Set[str] = set()
_export_lifecycle_locks: Dict[Tuple[int, str], asyncio.Lock] = {}


def _get_export_lifecycle_lock(export_id: str) -> asyncio.Lock:
    """Returns a loop-scoped asyncio.Lock serializing terminal state & file promotion."""
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0
    key = (loop_id, export_id)
    lock = _export_lifecycle_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _export_lifecycle_locks[key] = lock
    return lock


def redact_host_paths(text: str) -> str:
    """Replaces host workstation/home directory prefixes with generic workspace tokens."""
    if not text:
        return ""
    cleaned = str(text)
    workspace_root = settings.STORAGE_DIR.parent.resolve()
    home_dir = Path.home().resolve()
    candidates = [
        (str(workspace_root), "<workspace>"),
        (str(workspace_root).replace("\\", "/"), "<workspace>"),
        (str(home_dir), "<home>"),
        (str(home_dir).replace("\\", "/"), "<home>"),
    ]
    for raw_prefix, replacement in candidates:
        if raw_prefix:
            cleaned = cleaned.replace(raw_prefix, replacement)
    # Catch any remaining Windows or POSIX home prefixes
    cleaned = re.sub(r"[A-Za-z]:[/\\]Users[/\\][^/\\\s'\"]+", "<home>", cleaned)
    return cleaned


@dataclass(frozen=True)
class BurnInPrerequisites:
    """Validated inputs required before queuing a subtitle burn-in job."""

    clip: Clip
    track: SubtitleTrack
    source_path: Path
    ass_path: Path
    source_probe: ClipProbeResult
    has_audio: bool


def escape_ffmpeg_filter_path(path: Path) -> str:
    """Escapes a filesystem path for FFmpeg's unquoted `-vf ass=filename=...` option.

    FFmpeg parses filtergraphs in two passes (filtergraph level, then avfilter option
    level). Converting Windows backslashes to forward slashes first and applying the
    two-level escaping sequence handles drive letters (`C:`), spaces, quotes, commas,
    semicolons, equals signs, and brackets safely on Windows.
    """
    posix_path = str(path.resolve()).replace("\\", "/")
    return (
        posix_path
        .replace(":", "\\\\:")
        .replace("'", "\\\\\\'")
        .replace(",", "\\,")
        .replace(";", "\\;")
        .replace("[", "\\[")
        .replace("]", "\\]")
        .replace("=", "\\=")
        .replace(" ", "\\ ")
    )


def build_ass_burn_filter(ass_path: Path) -> str:
    """Builds the FFmpeg libass video filter string for burning in an ASS file."""
    return f"ass=filename={escape_ffmpeg_filter_path(ass_path)}"


def resolve_stored_path(raw_path: str, allowed_root: Optional[Path] = None) -> Path:
    """Resolves a stored relative or absolute path and enforces root containment."""
    if not raw_path or not isinstance(raw_path, str):
        raise InvalidFileFormatError("Stored media path is empty or invalid.")

    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = settings.STORAGE_DIR.parent / candidate

    resolved = candidate.resolve()
    root = (allowed_root or settings.STORAGE_DIR).resolve()
    if not resolved.is_relative_to(root):
        raise AppException(
            status_code=400,
            detail="Path traversal security violation detected.",
            error_code="PATH_TRAVERSAL_DENIED",
        )
    return resolved


def resolve_export_disk_path(raw_path: Optional[str]) -> Optional[Path]:
    """Safely resolves an ExportJob output_path, strictly contained within EXPORT_DIR."""
    if not raw_path:
        return None
    workspace_root = settings.STORAGE_DIR.parent.resolve()
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = workspace_root / candidate
    resolved = candidate.resolve()
    if not resolved.is_relative_to(settings.EXPORT_DIR.resolve()):
        return None
    return resolved


def format_public_export_path(raw_path: Optional[str], fallback_filename: Optional[str] = None) -> Optional[str]:
    """Ensures API responses never leak raw host OS directory prefixes for export paths."""
    if not raw_path:
        return None
    resolved = resolve_export_disk_path(raw_path)
    if resolved is not None:
        workspace_root = settings.STORAGE_DIR.parent.resolve()
        try:
            return resolved.relative_to(workspace_root).as_posix()
        except ValueError:
            return f"storage/exports/{resolved.name}"
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        return raw_path.replace("\\", "/")
    return fallback_filename or candidate.name


def sanitize_filename_slug(title: str, max_len: int = 48) -> str:
    """Converts a clip title into a safe cross-platform filename stem."""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (title or "clip").strip()).strip("_")
    return (cleaned or "clip")[:max_len]


def build_safe_export_paths(
    clip_id: str,
    clip_title: str,
    export_id: str,
    source_path: Optional[Path] = None,
) -> Tuple[str, str, Path, Path]:
    """Constructs unique non-overwriting export filename, relative DB path, final path, and temp path."""
    validate_clip_id(clip_id)
    safe_export_id = validate_clip_id(export_id)

    slug = sanitize_filename_slug(clip_title)
    output_filename = f"{slug}_{safe_export_id[:8]}_subtitled.mp4"
    relative_output_path = f"storage/exports/{safe_export_id}.mp4"

    export_root = settings.EXPORT_DIR.resolve()
    temp_root = settings.TEMP_DIR.resolve()
    export_root.mkdir(parents=True, exist_ok=True)
    temp_root.mkdir(parents=True, exist_ok=True)

    final_path = (export_root / f"{safe_export_id}.mp4").resolve()
    temp_path = (temp_root / f"{safe_export_id}.tmp.mp4").resolve()

    if not final_path.is_relative_to(export_root) or not temp_path.is_relative_to(temp_root):
        raise AppException(
            status_code=400,
            detail="Export path containment check failed.",
            error_code="PATH_TRAVERSAL_DENIED",
        )

    if source_path is not None and final_path == source_path.resolve():
        raise ConflictError("Export target path cannot overwrite the source clip.")

    return output_filename, relative_output_path, final_path, temp_path


def parse_ffmpeg_out_time_us(line: str, expected_duration_us: int) -> Optional[float]:
    """Parses FFmpeg `-progress pipe:1` `out_time_us=<n>` line into `[0.0, 99.0]`."""
    stripped = line.strip()
    if not stripped.startswith("out_time_us="):
        return None
    raw_val = stripped.split("=", 1)[1].strip()
    if not raw_val or raw_val.upper() == "N/A":
        return None
    try:
        out_us = int(raw_val)
    except ValueError:
        return None
    if out_us < 0 or expected_duration_us <= 0:
        return None
    pct = (out_us / float(expected_duration_us)) * 100.0
    return round(min(99.0, max(0.0, pct)), 1)


async def select_burn_in_encoder(
    target_fps: float = 30.0,
    crf: int = 20,
    force_cpu: bool = False,
) -> Tuple[str, List[str]]:
    """Detects usable hardware encoder at runtime and falls back to CPU libx264."""
    return await get_video_encoder_args(
        target_fps=target_fps,
        crf=crf,
        force_cpu=force_cpu,
    )


def build_ffmpeg_burn_in_command(
    source_path: Path,
    ass_path: Path,
    temp_output_path: Path,
    encoder_args: List[str],
    audio_codec: Optional[str],
) -> List[str]:
    """Builds a shell-free argument list for FFmpeg subtitle burn-in."""
    cmd: List[str] = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-i",
        str(source_path),
        "-vf",
        build_ass_burn_filter(ass_path),
        *encoder_args,
    ]
    if audio_codec:
        if audio_codec.lower() == "aac":
            cmd.extend(["-c:a", "copy"])
        else:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000"])
    else:
        cmd.append("-an")

    cmd.extend([
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(temp_output_path),
    ])
    return cmd


async def validate_burned_export_output(
    file_path: Path,
    expected_duration_seconds: float,
    expected_width: int,
    expected_height: int,
    expect_audio: bool,
    duration_tolerance_seconds: float = DEFAULT_DURATION_TOLERANCE_SECONDS,
) -> ClipProbeResult:
    """Probes rendered burn-in MP4 and strictly validates container, streams, dimensions, and duration."""
    probe = await validate_clip_output(
        file_path=file_path,
        expected_duration_seconds=expected_duration_seconds,
        expected_width=expected_width,
        expected_height=expected_height,
        source_has_audio=expect_audio,
        duration_tolerance_seconds=duration_tolerance_seconds,
    )
    if not probe.valid:
        return probe

    if not probe.video_codec:
        return ClipProbeResult(
            valid=False,
            file_size_bytes=probe.file_size_bytes,
            duration_seconds=probe.duration_seconds,
            width=probe.width,
            height=probe.height,
            video_codec=probe.video_codec,
            audio_codec=probe.audio_codec,
            fps=probe.fps,
            format_name=probe.format_name,
            error_message="Rendered output contains no valid video stream.",
        )

    if abs(probe.duration_seconds - expected_duration_seconds) > duration_tolerance_seconds:
        return ClipProbeResult(
            valid=False,
            file_size_bytes=probe.file_size_bytes,
            duration_seconds=probe.duration_seconds,
            width=probe.width,
            height=probe.height,
            video_codec=probe.video_codec,
            audio_codec=probe.audio_codec,
            fps=probe.fps,
            format_name=probe.format_name,
            error_message=(
                f"Rendered duration {probe.duration_seconds:.3f}s differs from source duration "
                f"{expected_duration_seconds:.3f}s beyond tolerance {duration_tolerance_seconds:.2f}s."
            ),
        )

    if expect_audio and not probe.audio_codec:
        return ClipProbeResult(
            valid=False,
            file_size_bytes=probe.file_size_bytes,
            duration_seconds=probe.duration_seconds,
            width=probe.width,
            height=probe.height,
            video_codec=probe.video_codec,
            audio_codec=probe.audio_codec,
            fps=probe.fps,
            format_name=probe.format_name,
            error_message="Source clip contains audio, but rendered output is missing an audio stream.",
        )

    return probe


def _cleanup_file(path: Optional[Path]) -> bool:
    if path and path.exists():
        try:
            path.unlink()
            return True
        except OSError as exc:
            logger.warning("Failed to remove temporary/scratch file %s: %s", redact_host_paths(str(path)), exc)
            return False
    return True


def _atomic_promote_file(temp_path: Path, final_path: Path) -> None:
    """Moves staged temp file to final_path atomically, handling cross-volume EXDEV."""
    try:
        os.replace(temp_path, final_path)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        staging_neighbor = final_path.with_suffix(".staging.mp4")
        try:
            shutil.copyfile(temp_path, staging_neighbor)
            os.replace(staging_neighbor, final_path)
            _cleanup_file(temp_path)
        except Exception:
            _cleanup_file(staging_neighbor)
            raise


def build_mp4_stream_response(request: Request, resolved_path: Path) -> Response:
    """Builds HTTP 200 or 206 Partial Content stream response for a validated MP4 file."""
    try:
        file_size = resolved_path.stat().st_size
    except FileNotFoundError as exc:
        raise NotFoundError(f"Rendered export file '{resolved_path.name}' was not found on disk.") from exc
    if file_size == 0:
        raise InvalidFileFormatError("Rendered MP4 file on disk is empty (0 bytes).")

    media_type = "video/mp4"
    range_header = request.headers.get("range")
    if not range_header:
        async def full_stream() -> AsyncGenerator[bytes, None]:
            chunk_size = 128 * 1024
            with open(resolved_path, "rb") as f:
                while chunk := f.read(chunk_size):
                    yield chunk

        return StreamingResponse(
            full_stream(),
            status_code=status.HTTP_200_OK,
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(file_size),
                "Content-Type": media_type,
            },
            media_type=media_type,
        )

    if not range_header.startswith("bytes="):
        return Response(
            status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
            headers={"Content-Range": f"bytes */{file_size}"},
        )

    range_val = range_header[len("bytes="):].strip()
    try:
        if not RANGE_HEADER_PATTERN.match(range_val):
            return Response(
                status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        parts = range_val.split("-", 1)
        if parts[0] == "" and parts[1] == "":
            raise ValueError("Empty byte range")
        if parts[0] == "":
            suffix_len = int(parts[1])
            start_byte = file_size if suffix_len == 0 else max(0, file_size - suffix_len)
            end_byte = file_size - 1
        elif parts[1] == "":
            start_byte = int(parts[0])
            end_byte = file_size - 1
        else:
            start_byte = int(parts[0])
            end_byte = int(parts[1])

        if start_byte >= file_size or end_byte >= file_size or start_byte > end_byte or start_byte < 0:
            return Response(
                status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
                headers={"Content-Range": f"bytes */{file_size}"},
            )

        content_length = (end_byte - start_byte) + 1

        async def range_stream() -> AsyncGenerator[bytes, None]:
            chunk_size = 128 * 1024
            with open(resolved_path, "rb") as f:
                f.seek(start_byte)
                bytes_left = content_length
                while bytes_left > 0:
                    data = f.read(min(chunk_size, bytes_left))
                    if not data:
                        break
                    bytes_left -= len(data)
                    yield data

        return StreamingResponse(
            range_stream(),
            status_code=status.HTTP_206_PARTIAL_CONTENT,
            headers={
                "Content-Range": f"bytes {start_byte}-{end_byte}/{file_size}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(content_length),
                "Content-Type": media_type,
            },
            media_type=media_type,
        )
    except (ValueError, IndexError):
        return Response(
            status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
            headers={"Content-Range": f"bytes */{file_size}"},
        )


def _check_disk_space(target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        usage = shutil.disk_usage(target_dir)
    except OSError:
        return
    if usage.free < MIN_REQUIRED_FREE_SPACE_BYTES:
        raise InsufficientStorageError(
            f"Insufficient free disk space in '{target_dir.name}' for video export render."
        )


async def validate_burn_in_prerequisites(
    clip_id: str,
    db: AsyncSession,
) -> BurnInPrerequisites:
    """Validates clip readiness, source MP4 integrity, compiled track state, ASS file, and disk space."""
    try:
        safe_clip_id = validate_clip_id(clip_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    clip_res = await db.execute(select(Clip).where(Clip.id == safe_clip_id))
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{safe_clip_id}' was not found.")

    if clip.status != "COMPLETED":
        raise ConflictError(
            f"Clip '{safe_clip_id}' must be COMPLETED before subtitle burn-in (current status: '{clip.status}')."
        )

    current_mode = clip.conversion_mode or clip.aspect_ratio_mode
    if clip.rendered_start_ms is not None and (
        clip.rendered_start_ms != clip.start_ms
        or clip.rendered_end_ms != clip.end_ms
        or (clip.rendered_conversion_mode or current_mode) != current_mode
    ):
        raise ConflictError(
            "Clip timing or framing was modified after the 9:16 MP4 was rendered. "
            "Re-render the 9:16 clip video before burning subtitles."
        )

    if not clip.output_path:
        raise NotFoundError(f"Clip '{safe_clip_id}' has no generated video file path.")

    source_path = resolve_stored_path(clip.output_path, allowed_root=settings.STORAGE_DIR)
    if not source_path.is_file() or source_path.stat().st_size == 0:
        raise NotFoundError(f"Source clip file '{source_path.name}' is missing or empty on disk.")

    expected_w = clip.width or 1080
    expected_h = clip.height or 1920
    source_probe = await validate_clip_output(
        file_path=source_path,
        expected_duration_seconds=max(0.1, (clip.duration_ms or 1000) / 1000.0),
        expected_width=expected_w,
        expected_height=expected_h,
        source_has_audio=False,
        duration_tolerance_seconds=2.0,
    )
    if not source_probe.valid:
        raise InvalidFileFormatError(
            f"Source clip MP4 failed FFprobe integrity check: {source_probe.error_message}"
        )

    track = await get_active_subtitle_track_for_clip(db, safe_clip_id)
    if not track:
        raise NotFoundError(f"No active subtitle track found for clip '{safe_clip_id}'.")

    if not track.is_enabled:
        raise ValidationError("Subtitles are disabled on the active track for this clip.")

    if clip.duration_ms and clip.duration_ms > 0 and track.events:
        for ev in track.events:
            if ev.end_ms > clip.duration_ms:
                raise ConflictError(
                    f"Subtitle event timing ({ev.end_ms} ms) exceeds current clip duration ({clip.duration_ms} ms). "
                    "Re-sync or trim out-of-range subtitles before burning MP4."
                )

    if track.compile_status != "COMPILED":
        raise ConflictError(
            f"Active subtitle track is not compiled (status: '{track.compile_status}'). "
            "Save or compile subtitles before rendering."
        )

    ass_path = get_ass_file_path(safe_clip_id)
    if track.ass_file_path:
        track_ass = resolve_stored_path(track.ass_file_path, allowed_root=settings.SUBTITLES_DIR)
        if track_ass != ass_path:
            raise ConflictError("Subtitle track ASS path mismatch detected; recompile subtitles before rendering.")

    if not ass_path.is_file():
        raise NotFoundError(f"Compiled ASS subtitle file for clip '{safe_clip_id}' was not found on disk.")

    try:
        ass_content = ass_path.read_text(encoding="utf-8")
        validate_ass_document(ass_content)
    except (OSError, UnicodeDecodeError, AssDocumentError) as exc:
        raise InvalidFileFormatError(f"Compiled ASS subtitle file is invalid or unreadable: {exc}") from exc

    _check_disk_space(settings.EXPORT_DIR)
    _check_disk_space(settings.TEMP_DIR)

    return BurnInPrerequisites(
        clip=clip,
        track=track,
        source_path=source_path,
        ass_path=ass_path,
        source_probe=source_probe,
        has_audio=bool(source_probe.audio_codec),
    )


async def create_and_enqueue_burn_in_job(
    clip_id: str,
    db: AsyncSession,
    force_cpu: bool = False,
) -> Tuple[ProcessingJob, ExportJob]:
    """Validates inputs, creates persistent ExportJob + ProcessingJob records, and enqueues render."""
    prereq = await validate_burn_in_prerequisites(clip_id, db)

    if job_queue.is_video_active(prereq.clip.video_id):
        raise ConflictError(
            f"A background processing or render job is already active for video '{prereq.clip.video_id}'."
        )

    existing_active = await db.execute(
        select(ExportJob).where(
            ExportJob.clip_id == prereq.clip.id,
            ExportJob.status.in_(ACTIVE_EXPORT_STATUSES),
        )
    )
    if existing_active.scalar_one_or_none() is not None:
        raise ConflictError(f"A subtitle burn-in render is already queued or rendering for clip '{prereq.clip.id}'.")

    target_fps = prereq.source_probe.fps or prereq.clip.fps or 30.0
    selected_encoder, _ = await select_burn_in_encoder(target_fps=target_fps, force_cpu=force_cpu)

    export_id = str(uuid.uuid4())
    proc_job_id = str(uuid.uuid4())
    output_filename, relative_output_path, final_path, temp_path = build_safe_export_paths(
        clip_id=prereq.clip.id,
        clip_title=prereq.clip.title,
        export_id=export_id,
        source_path=prereq.source_path,
    )

    export_job = ExportJob(
        id=export_id,
        clip_id=prereq.clip.id,
        video_id=prereq.clip.video_id,
        output_filename=output_filename,
        output_path=relative_output_path,
        resolution=f"{prereq.source_probe.width}x{prereq.source_probe.height}",
        fps=target_fps,
        encoder=selected_encoder,
        status="QUEUED",
        progress_percent=0.0,
    )
    proc_job = ProcessingJob(
        id=proc_job_id,
        video_id=prereq.clip.video_id,
        job_type=JOB_TYPE_SUBTITLE_BURN_IN,
        status="QUEUED",
        progress_percent=0.0,
        current_step=f"Queued subtitle burn-in ({export_id[:8]})",
    )

    db.add(export_job)
    db.add(proc_job)
    await db.commit()
    await db.refresh(export_job)
    await db.refresh(proc_job)

    # Register bidirectional IDs before queue dispatch so immediate cancellation before
    # dequeue sees both IDs cleanly without relying solely on string matching.
    _active_proc_job_to_export[proc_job_id] = export_id
    _active_export_to_proc_job[export_id] = proc_job_id
    _active_burn_temp_files[export_id] = temp_path

    try:
        await job_queue.submit_job(
            job_id=proc_job_id,
            video_id=prereq.clip.video_id,
            handler=execute_subtitle_burn_in,
            job_args=(
                proc_job_id,
                export_id,
                prereq.clip.id,
                str(prereq.source_path),
                str(prereq.ass_path),
                str(final_path),
                str(temp_path),
                force_cpu,
            ),
        )
    except Exception:
        _active_proc_job_to_export.pop(proc_job_id, None)
        _active_export_to_proc_job.pop(export_id, None)
        _active_burn_temp_files.pop(export_id, None)
        await _mark_burn_records_failed(proc_job_id, export_id, "Failed to enqueue subtitle burn-in job.")
        raise

    return proc_job, export_job


async def _mark_burn_records_failed(
    proc_job_id: str,
    export_id: str,
    error_message: str,
) -> None:
    now = datetime.now(timezone.utc)
    safe_msg = redact_host_paths(error_message)
    try:
        async with AsyncSessionLocal() as session:
            exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
            if exp and exp.status not in TERMINAL_EXPORT_STATUSES:
                exp.status = "FAILED"
                exp.error_message = safe_msg
                exp.process_pid = None
                exp.completed_at = now
            if job and job.status not in TERMINAL_EXPORT_STATUSES:
                job.status = "FAILED"
                job.current_step = "Subtitle burn-in failed"
                job.error_message = safe_msg
                job.process_pid = None
                job.completed_at = now
            await session.commit()
    except (OSError, SQLAlchemyError) as exc:
        logger.error("Failed persisting FAILED status for export=%s: %s", export_id, exc)


async def _mark_burn_records_cancelled(
    proc_job_id: str,
    export_id: str,
    reason: str = "Cancelled by user.",
) -> None:
    now = datetime.now(timezone.utc)
    safe_reason = redact_host_paths(reason)
    try:
        async with AsyncSessionLocal() as session:
            exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
            if exp and exp.status not in TERMINAL_EXPORT_STATUSES:
                exp.status = "CANCELLED"
                exp.error_message = safe_reason
                exp.process_pid = None
                exp.completed_at = now
            if job and job.status not in TERMINAL_EXPORT_STATUSES:
                job.status = "CANCELLED"
                job.current_step = "Cancelled"
                job.error_message = safe_reason
                job.process_pid = None
                job.completed_at = now
            await session.commit()
    except (OSError, SQLAlchemyError) as exc:
        logger.error("Failed persisting CANCELLED status for export=%s: %s", export_id, exc)


def _is_cancelled(proc_job_id: str, export_id: str) -> bool:
    return (
        export_id in _cancelled_export_ids
        or proc_job_id in _cancelled_proc_job_ids
        or proc_job_id in job_queue._cancelled_job_ids
    )


async def execute_subtitle_burn_in(
    proc_job_id: str,
    export_id: str,
    clip_id: str,
    source_path_str: str,
    ass_path_str: str,
    final_path_str: str,
    temp_path_str: str,
    force_cpu: bool = False,
) -> None:
    """Background worker executing FFmpeg libass subtitle burn-in with progress & validation."""
    source_path = Path(source_path_str)
    ass_path = Path(ass_path_str)
    final_path = Path(final_path_str)
    temp_path = Path(temp_path_str)

    _active_proc_job_to_export[proc_job_id] = export_id
    _active_export_to_proc_job[export_id] = proc_job_id
    _active_burn_temp_files[export_id] = temp_path

    start_wall = time.monotonic()
    lifecycle_lock = _get_export_lifecycle_lock(export_id)
    promoted_to_final = False

    try:
        async with lifecycle_lock:
            if _is_cancelled(proc_job_id, export_id):
                await _mark_burn_records_cancelled(proc_job_id, export_id, "Job cancelled while queued.")
                return
            async with AsyncSessionLocal() as session:
                exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
                job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
                if not exp or exp.status == "CANCELLED" or (job and job.status == "CANCELLED"):
                    _cancelled_export_ids.add(export_id)
                    await _mark_burn_records_cancelled(proc_job_id, export_id, "Job cancelled while queued.")
                    return

        if not source_path.is_file() or not ass_path.is_file():
            await _mark_burn_records_failed(
                proc_job_id,
                export_id,
                "Source clip or compiled ASS file was removed before render started.",
            )
            return

        try:
            validate_ass_document(ass_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, AssDocumentError) as exc:
            await _mark_burn_records_failed(proc_job_id, export_id, f"Invalid ASS subtitle file: {exc}")
            return

        async with AsyncSessionLocal() as session:
            exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            clip = (await session.execute(select(Clip).where(Clip.id == clip_id))).scalar_one_or_none()
            if not exp or not clip:
                return
            expected_w = clip.width or 1080
            expected_h = clip.height or 1920
            fallback_duration_s = max(0.1, (clip.duration_ms or 1000) / 1000.0)
            target_fps = float(exp.fps or clip.fps or 30.0)

        source_probe = await validate_clip_output(
            file_path=source_path,
            expected_duration_seconds=fallback_duration_s,
            expected_width=expected_w,
            expected_height=expected_h,
            source_has_audio=False,
            duration_tolerance_seconds=2.0,
        )
        if not source_probe.valid:
            await _mark_burn_records_failed(
                proc_job_id,
                export_id,
                f"Source clip probe failed: {source_probe.error_message}",
            )
            return

        encoder_name, encoder_args = await select_burn_in_encoder(
            target_fps=source_probe.fps or target_fps,
            crf=20,
            force_cpu=force_cpu,
        )

        temp_path.parent.mkdir(parents=True, exist_ok=True)
        final_path.parent.mkdir(parents=True, exist_ok=True)
        _cleanup_file(temp_path)

        now_start = datetime.now(timezone.utc)
        async with lifecycle_lock:
            if _is_cancelled(proc_job_id, export_id):
                await _mark_burn_records_cancelled(proc_job_id, export_id, "Job cancelled before FFmpeg launch.")
                return
            async with AsyncSessionLocal() as session:
                exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
                job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
                if not exp or exp.status == "CANCELLED" or (job and job.status == "CANCELLED"):
                    await _mark_burn_records_cancelled(proc_job_id, export_id, "Job cancelled before FFmpeg launch.")
                    return
                exp.status = "RENDERING"
                exp.encoder = encoder_name[:32]
                exp.progress_percent = 0.0
                exp.started_at = now_start
                if job:
                    job.status = "PROCESSING"
                    job.progress_percent = 0.0
                    job.current_step = f"Burning ({export_id[:8]}) [{encoder_name}]"[:64]
                    job.started_at = now_start
                await session.commit()

        cmd = build_ffmpeg_burn_in_command(
            source_path=source_path,
            ass_path=ass_path,
            temp_output_path=temp_path,
            encoder_args=encoder_args,
            audio_codec=source_probe.audio_codec,
        )

        logger.info("Starting FFmpeg subtitle burn-in export=%s encoder=%s", export_id, encoder_name)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _active_burn_processes[export_id] = proc

        async with AsyncSessionLocal() as session:
            exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
            if exp:
                exp.process_pid = proc.pid
            if job:
                job.process_pid = proc.pid
            await session.commit()

        expected_duration_us = max(1, int(source_probe.duration_seconds * 1_000_000))
        stderr_tail: deque[str] = deque(maxlen=40)
        last_pct = 0.0
        last_update_time = time.monotonic()

        async def _drain_stderr() -> None:
            if not proc.stderr:
                return
            while True:
                raw_line = await proc.stderr.readline()
                if not raw_line:
                    break
                text = raw_line.decode("utf-8", errors="replace").strip()
                if text:
                    stderr_tail.append(text)

        async def _read_progress() -> None:
            nonlocal last_pct, last_update_time
            if not proc.stdout:
                return
            while True:
                if _is_cancelled(proc_job_id, export_id):
                    if proc.returncode is None:
                        try:
                            proc.terminate()
                        except ProcessLookupError:
                            pass
                    break
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                line = raw_line.decode("utf-8", errors="replace")
                pct = parse_ffmpeg_out_time_us(line, expected_duration_us)
                if pct is None:
                    continue
                now_mono = time.monotonic()
                if (pct - last_pct >= 2.0) or (now_mono - last_update_time >= 0.75 and pct > last_pct):
                    last_pct = pct
                    last_update_time = now_mono
                    async with AsyncSessionLocal() as session:
                        exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
                        job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
                        if exp and exp.status == "RENDERING":
                            exp.progress_percent = pct
                        if job and job.status == "PROCESSING":
                            job.progress_percent = pct
                        await session.commit()

        await asyncio.gather(_read_progress(), _drain_stderr())
        return_code = await proc.wait()

        if _is_cancelled(proc_job_id, export_id):
            async with lifecycle_lock:
                _cleanup_file(temp_path)
                await _mark_burn_records_cancelled(proc_job_id, export_id)
            return

        if return_code != 0:
            _cleanup_file(temp_path)
            tail_msg = " | ".join(list(stderr_tail)[-5:]) if stderr_tail else "No FFmpeg error output captured."
            await _mark_burn_records_failed(
                proc_job_id,
                export_id,
                f"FFmpeg subtitle burn-in failed (exit code {return_code}): {tail_msg}",
            )
            return

        # Validate rendered temporary file via FFprobe BEFORE promotion lock / atomic move
        output_probe = await validate_burned_export_output(
            file_path=temp_path,
            expected_duration_seconds=source_probe.duration_seconds,
            expected_width=source_probe.width,
            expected_height=source_probe.height,
            expect_audio=bool(source_probe.audio_codec),
            duration_tolerance_seconds=DEFAULT_DURATION_TOLERANCE_SECONDS,
        )
        if not output_probe.valid:
            async with lifecycle_lock:
                if _is_cancelled(proc_job_id, export_id):
                    _cleanup_file(temp_path)
                    await _mark_burn_records_cancelled(proc_job_id, export_id)
                    return
            _cleanup_file(temp_path)
            await _mark_burn_records_failed(
                proc_job_id,
                export_id,
                f"Export validation failed: {output_probe.error_message}",
            )
            return

        # Point-of-No-Return Critical Section: serializes cancellation against promotion + DB completion
        async with lifecycle_lock:
            async with AsyncSessionLocal() as session:
                exp_check = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
                job_check = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
                if (
                    _is_cancelled(proc_job_id, export_id)
                    or not exp_check
                    or exp_check.status == "CANCELLED"
                    or (job_check and job_check.status == "CANCELLED")
                ):
                    _cleanup_file(temp_path)
                    await _mark_burn_records_cancelled(proc_job_id, export_id)
                    return

            _atomic_promote_file(temp_path, final_path)
            promoted_to_final = True
            elapsed_seconds = round(max(0.01, time.monotonic() - start_wall), 2)
            final_size = final_path.stat().st_size if final_path.exists() else output_probe.file_size_bytes
            completed_at = datetime.now(timezone.utc)

            # Retry transient SQLite lock errors cleanly; never delete valid promoted export if commit fails
            commit_err: Optional[Exception] = None
            for delay_s in (0.0, 0.1, 0.25):
                if delay_s:
                    await asyncio.sleep(delay_s)
                try:
                    async with AsyncSessionLocal() as session:
                        exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
                        job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
                        if exp:
                            exp.status = "COMPLETED"
                            exp.progress_percent = 100.0
                            exp.encoder = encoder_name[:32]
                            exp.file_size_bytes = final_size
                            exp.render_time_seconds = elapsed_seconds
                            exp.resolution = f"{output_probe.width}x{output_probe.height}"[:16]
                            exp.fps = float(output_probe.fps or target_fps)
                            exp.error_message = None
                            exp.process_pid = None
                            exp.completed_at = completed_at
                        if job:
                            job.status = "COMPLETED"
                            job.progress_percent = 100.0
                            job.current_step = "Completed"
                            job.error_message = None
                            job.process_pid = None
                            job.completed_at = completed_at
                        await session.commit()
                    commit_err = None
                    break
                except (OSError, SQLAlchemyError) as exc:
                    commit_err = exc

            if commit_err is not None:
                logger.error(
                    "SQLite completion persistence failed after promoting %s: %s",
                    redact_host_paths(str(final_path)),
                    commit_err,
                )
                await _mark_burn_records_failed(
                    proc_job_id,
                    export_id,
                    f"{POST_PROMOTION_DB_FAILURE_PREFIX} {commit_err}",
                )
                return

        logger.info(
            "Completed subtitle burn-in export=%s encoder=%s elapsed=%.2fs size=%d bytes",
            export_id,
            encoder_name,
            elapsed_seconds,
            final_size,
        )

    except asyncio.CancelledError:
        async with lifecycle_lock:
            if not promoted_to_final:
                _cleanup_file(temp_path)
            await _mark_burn_records_cancelled(proc_job_id, export_id, "Worker task cancelled.")
        raise
    except Exception as exc:
        logger.exception("Unexpected error during subtitle burn-in export=%s", export_id)
        async with lifecycle_lock:
            if not promoted_to_final:
                _cleanup_file(temp_path)
            msg = (
                f"{POST_PROMOTION_DB_FAILURE_PREFIX} {exc}"
                if promoted_to_final
                else f"Unexpected burn-in error: {exc}"
            )
            await _mark_burn_records_failed(proc_job_id, export_id, msg)
    finally:
        proc_obj = _active_burn_processes.pop(export_id, None)
        if proc_obj and proc_obj.returncode is None:
            try:
                proc_obj.kill()
            except ProcessLookupError:
                pass
        _active_proc_job_to_export.pop(proc_job_id, None)
        _active_export_to_proc_job.pop(export_id, None)
        _active_burn_temp_files.pop(export_id, None)
        _cancelled_export_ids.discard(export_id)
        _cancelled_proc_job_ids.discard(proc_job_id)


async def _terminate_active_process(export_id: str, cleanup_temp: bool = True) -> None:
    proc = _active_burn_processes.get(export_id)
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        except ProcessLookupError:
            pass
    if cleanup_temp:
        _cleanup_file(_active_burn_temp_files.get(export_id))


async def _find_linked_export_for_job(job: ProcessingJob, db: AsyncSession) -> Optional[ExportJob]:
    export_id = _active_proc_job_to_export.get(job.id)
    if export_id:
        exp = (await db.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
        if exp:
            return exp
    match = re.search(r"\(([a-f0-9-]{8})\)", job.current_step or "")
    stmt = select(ExportJob).where(
        ExportJob.video_id == job.video_id,
        ExportJob.status.in_(ACTIVE_EXPORT_STATUSES),
    )
    if match:
        stmt = stmt.where(ExportJob.id.startswith(match.group(1)))
    return (await db.execute(stmt)).scalar_one_or_none()


async def _find_linked_job_for_export(exp: ExportJob, db: AsyncSession) -> Optional[ProcessingJob]:
    proc_job_id = _active_export_to_proc_job.get(exp.id)
    if proc_job_id:
        job = (await db.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
        if job:
            return job
    jobs = (
        await db.execute(
            select(ProcessingJob).where(
                ProcessingJob.video_id == exp.video_id,
                ProcessingJob.job_type == JOB_TYPE_SUBTITLE_BURN_IN,
                ProcessingJob.status.in_(("QUEUED", "PROCESSING")),
            )
        )
    ).scalars().all()
    short = exp.id[:8]
    for candidate in jobs:
        if short in (candidate.current_step or ""):
            return candidate
    return jobs[0] if len(jobs) == 1 else None


async def mark_queued_burn_in_cancelled(proc_job_id: str, db: AsyncSession) -> None:
    """Synchronizes matching ExportJob when a queued SUBTITLE_BURN_IN ProcessingJob is cancelled."""
    _cancelled_proc_job_ids.add(proc_job_id)
    job = (await db.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
    if not job:
        return
    exp = await _find_linked_export_for_job(job, db)
    if exp and exp.status not in TERMINAL_EXPORT_STATUSES:
        _cancelled_export_ids.add(exp.id)
        exp.status = "CANCELLED"
        exp.error_message = "Job was cancelled by user while waiting in queue."
        exp.process_pid = None
        exp.completed_at = datetime.now(timezone.utc)


async def cancel_burn_in_by_job_id(proc_job_id: str, db: AsyncSession) -> bool:
    """Cancels an active SUBTITLE_BURN_IN ProcessingJob and its linked ExportJob safely."""
    _cancelled_proc_job_ids.add(proc_job_id)
    job = (await db.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
    exp = await _find_linked_export_for_job(job, db) if job else None
    export_id = exp.id if exp else _active_proc_job_to_export.get(proc_job_id)

    if export_id:
        _cancelled_export_ids.add(export_id)
        # Terminate subprocess immediately without deleting temp while validation might still read it
        await _terminate_active_process(export_id, cleanup_temp=False)

        async with _get_export_lifecycle_lock(export_id):
            await db.rollback()
            fresh_exp = (await db.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            fresh_job = (await db.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
            if fresh_exp and fresh_exp.status == "COMPLETED":
                _cancelled_export_ids.discard(export_id)
                _cancelled_proc_job_ids.discard(proc_job_id)
                raise ConflictError(
                    f"Export '{export_id}' has already completed final rendering and cannot be cancelled."
                )
            now = datetime.now(timezone.utc)
            if fresh_exp and fresh_exp.status not in TERMINAL_EXPORT_STATUSES:
                _cleanup_file(_active_burn_temp_files.get(export_id))
                fresh_exp.status = "CANCELLED"
                fresh_exp.error_message = "Cancelled by user."
                fresh_exp.process_pid = None
                fresh_exp.completed_at = now
            if fresh_job and fresh_job.status not in TERMINAL_EXPORT_STATUSES:
                fresh_job.status = "CANCELLED"
                fresh_job.current_step = "Cancelled by user"
                fresh_job.error_message = "Cancelled by user."
                fresh_job.process_pid = None
                fresh_job.completed_at = now
            await db.commit()
        return True

    now = datetime.now(timezone.utc)
    if job and job.status not in TERMINAL_EXPORT_STATUSES:
        job.status = "CANCELLED"
        job.current_step = "Cancelled by user"
        job.error_message = "Cancelled by user."
        job.process_pid = None
        job.completed_at = now
        await db.commit()
    return True


async def cancel_burn_in_by_export_id(export_id: str, db: AsyncSession) -> ExportJob:
    """Cancels a queued or active ExportJob cleanly (and linked ProcessingJob if present)."""
    exp = (await db.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
    if not exp:
        raise NotFoundError(f"Export record '{export_id}' was not found.")

    if exp.status in TERMINAL_EXPORT_STATUSES:
        raise ConflictError(
            f"Export '{export_id}' is already in terminal state '{exp.status}' and cannot be cancelled."
        )

    _cancelled_export_ids.add(export_id)
    linked_job = await _find_linked_job_for_export(exp, db)
    proc_job_id = linked_job.id if linked_job else _active_export_to_proc_job.get(export_id)
    if proc_job_id:
        _cancelled_proc_job_ids.add(proc_job_id)

    # Terminate FFmpeg subprocess cleanly if running (before taking promotion lock)
    if export_id in _active_burn_processes:
        await _terminate_active_process(export_id, cleanup_temp=False)

    if proc_job_id:
        try:
            await job_queue.cancel_job(proc_job_id, db)
        except ConflictError as exc:
            # Refresh snapshot after commit lock contention
            await db.rollback()
            fresh_after = (await db.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            if fresh_after and fresh_after.status == "COMPLETED":
                _cancelled_export_ids.discard(export_id)
                raise ConflictError(
                    f"Export '{export_id}' has already completed final rendering and cannot be cancelled."
                ) from exc
        except NotFoundError:
            pass

    async with _get_export_lifecycle_lock(export_id):
        await db.rollback()
        fresh_exp = (await db.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
        if not fresh_exp:
            raise NotFoundError(f"Export record '{export_id}' was not found.")
        if fresh_exp.status == "COMPLETED":
            _cancelled_export_ids.discard(export_id)
            raise ConflictError(
                f"Export '{export_id}' has already completed final rendering and cannot be cancelled."
            )
        if fresh_exp.status not in TERMINAL_EXPORT_STATUSES:
            _cleanup_file(_active_burn_temp_files.get(export_id))
            fresh_exp.status = "CANCELLED"
            fresh_exp.error_message = "Cancelled by user."
            fresh_exp.process_pid = None
            fresh_exp.completed_at = datetime.now(timezone.utc)
            if proc_job_id:
                fresh_job = (
                    await db.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))
                ).scalar_one_or_none()
                if fresh_job and fresh_job.status not in TERMINAL_EXPORT_STATUSES:
                    fresh_job.status = "CANCELLED"
                    fresh_job.current_step = "Cancelled by user"
                    fresh_job.error_message = "Cancelled by user."
                    fresh_job.process_pid = None
                    fresh_job.completed_at = datetime.now(timezone.utc)
            await db.commit()
            await db.refresh(fresh_exp)
        return fresh_exp


async def reconcile_incomplete_exports(db: AsyncSession) -> Dict[str, int]:
    """Reconciles incomplete/interrupted exports and temp scratch files after unclean restart or DB error.

    - Purges orphan `.tmp.mp4` files in `storage/temp/` and `.staging.mp4` files in `storage/exports/`.
    - Re-validates promoted files residing in `storage/exports/` via FFprobe when their DB record was
      left `QUEUED`/`RENDERING` or failed strictly during post-promotion DB commit:
      - If valid: recovers DB `ExportJob` (+ linked `ProcessingJob`) to `COMPLETED`.
      - If invalid/corrupted: discards corrupted file and marks `FAILED` / `INTERRUPTED`.
    - Marks remaining interrupted `SUBTITLE_BURN_IN` `ProcessingJob` rows as `INTERRUPTED`.
    """
    purged_scratch = 0
    recovered_completed = 0
    marked_failed = 0
    marked_interrupted = 0

    settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    settings.EXPORT_DIR.mkdir(parents=True, exist_ok=True)

    for tmp_file in settings.TEMP_DIR.glob("*.tmp.mp4"):
        if _cleanup_file(tmp_file):
            purged_scratch += 1

    for stg_file in settings.EXPORT_DIR.glob("*.staging.mp4"):
        if _cleanup_file(stg_file):
            purged_scratch += 1

    candidates = (
        await db.execute(
            select(ExportJob).where(
                ExportJob.status.in_(ACTIVE_EXPORT_STATUSES)
                | (
                    (ExportJob.status == "FAILED")
                    & ExportJob.error_message.startswith(POST_PROMOTION_DB_FAILURE_PREFIX)
                )
            )
        )
    ).scalars().all()

    now = datetime.now(timezone.utc)
    handled_job_ids: Set[str] = set()
    for exp in candidates:
        linked_job = await _find_linked_job_for_export(exp, db)
        if linked_job:
            handled_job_ids.add(linked_job.id)
        final_path = resolve_export_disk_path(exp.output_path) or (settings.EXPORT_DIR.resolve() / f"{exp.id}.mp4")

        recovered = False
        if final_path.is_file() and final_path.stat().st_size > 0:
            clip = (await db.execute(select(Clip).where(Clip.id == exp.clip_id))).scalar_one_or_none()
            expected_w = (clip.width if clip and clip.width else 1080)
            expected_h = (clip.height if clip and clip.height else 1920)
            expected_dur = (clip.duration_ms / 1000.0) if clip and clip.duration_ms else 1.0
            expect_audio = bool(clip and clip.audio_codec)
            probe = await validate_burned_export_output(
                file_path=final_path,
                expected_duration_seconds=expected_dur,
                expected_width=expected_w,
                expected_height=expected_h,
                expect_audio=expect_audio,
                duration_tolerance_seconds=2.0,
            )
            if probe.valid:
                exp.status = "COMPLETED"
                exp.progress_percent = 100.0
                exp.file_size_bytes = final_path.stat().st_size
                exp.resolution = f"{probe.width}x{probe.height}"[:16]
                exp.fps = float(probe.fps or exp.fps or 30.0)
                exp.error_message = None
                exp.process_pid = None
                exp.completed_at = exp.completed_at or now
                if linked_job:
                    linked_job.status = "COMPLETED"
                    linked_job.progress_percent = 100.0
                    linked_job.current_step = "Recovered verified export"
                    linked_job.error_message = None
                    linked_job.process_pid = None
                    linked_job.completed_at = linked_job.completed_at or now
                recovered = True
                recovered_completed += 1
            else:
                if _cleanup_file(final_path):
                    purged_scratch += 1

        if not recovered:
            exp.status = "FAILED"
            exp.process_pid = None
            exp.error_message = "Export interrupted before completion; safe to retry subtitle burn-in."
            exp.completed_at = exp.completed_at or now
            marked_failed += 1
            if linked_job and linked_job.status not in TERMINAL_EXPORT_STATUSES:
                linked_job.status = "INTERRUPTED"
                linked_job.current_step = "Interrupted"
                linked_job.error_message = "Export interrupted by application restart."
                linked_job.process_pid = None
                linked_job.completed_at = linked_job.completed_at or now
                marked_interrupted += 1

    await db.flush()

    orphaned_jobs = (
        await db.execute(
            select(ProcessingJob).where(
                ProcessingJob.job_type == JOB_TYPE_SUBTITLE_BURN_IN,
                ProcessingJob.status.in_(("QUEUED", "PROCESSING")),
            )
        )
    ).scalars().all()
    for pjob in orphaned_jobs:
        if pjob.id in handled_job_ids:
            continue
        pjob.status = "INTERRUPTED"
        pjob.current_step = "Interrupted"
        pjob.error_message = pjob.error_message or "Export job interrupted before completion."
        pjob.process_pid = None
        pjob.completed_at = pjob.completed_at or now
        marked_interrupted += 1

    await db.commit()
    return {
        "purged_scratch": purged_scratch,
        "recovered_completed": recovered_completed,
        "marked_failed": marked_failed,
        "marked_interrupted": marked_interrupted,
    }
