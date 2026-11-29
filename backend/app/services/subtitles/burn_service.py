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

# Process & cancellation tracking registries (keyed by export_id unless noted)
_active_burn_processes: Dict[str, asyncio.subprocess.Process] = {}
_active_proc_job_to_export: Dict[str, str] = {}
_active_export_to_proc_job: Dict[str, str] = {}
_active_burn_temp_files: Dict[str, Path] = {}
_cancelled_export_ids: Set[str] = set()
_cancelled_proc_job_ids: Set[str] = set()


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
    """Safely resolves an ExportJob output_path without allowing traversal outside workspace."""
    if not raw_path:
        return None
    workspace_root = settings.STORAGE_DIR.parent.resolve()
    candidate = Path(raw_path)
    if not candidate.is_absolute():
        candidate = workspace_root / candidate
    resolved = candidate.resolve()
    if not (
        resolved.is_relative_to(settings.EXPORT_DIR.resolve())
        or resolved.is_relative_to(settings.STORAGE_DIR.resolve())
        or resolved.is_relative_to(settings.DATA_DIR.resolve())
    ):
        return None
    return resolved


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


def _cleanup_file(path: Optional[Path]) -> None:
    if path and path.exists():
        try:
            path.unlink()
        except OSError:
            pass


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
    file_size = resolved_path.stat().st_size
    if file_size == 0:
        raise InvalidFileFormatError("Rendered MP4 file on disk is empty (0 bytes).")

    media_type = "video/mp4"
    range_header = request.headers.get("range")
    if not range_header or not range_header.startswith("bytes="):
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

    range_val = range_header.replace("bytes=", "").strip()
    try:
        if "-" not in range_val:
            return Response(
                status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
                headers={"Content-Range": f"bytes */{file_size}"},
            )
        parts = range_val.split("-", 1)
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

    return proc_job, export_job


async def _mark_burn_records_failed(
    proc_job_id: str,
    export_id: str,
    error_message: str,
) -> None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
        job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
        if exp:
            exp.status = "FAILED"
            exp.error_message = error_message
            exp.process_pid = None
            exp.completed_at = now
        if job:
            job.status = "FAILED"
            job.current_step = "Subtitle burn-in failed"
            job.error_message = error_message
            job.process_pid = None
            job.completed_at = now
        await session.commit()


async def _mark_burn_records_cancelled(
    proc_job_id: str,
    export_id: str,
    reason: str = "Cancelled by user.",
) -> None:
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
        job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
        if exp and exp.status not in TERMINAL_EXPORT_STATUSES:
            exp.status = "CANCELLED"
            exp.error_message = reason
            exp.process_pid = None
            exp.completed_at = now
        if job and job.status not in TERMINAL_EXPORT_STATUSES:
            job.status = "CANCELLED"
            job.current_step = "Cancelled"
            job.error_message = reason
            job.process_pid = None
            job.completed_at = now
        await session.commit()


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

    try:
        if _is_cancelled(proc_job_id, export_id):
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
        async with AsyncSessionLocal() as session:
            exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
            if exp:
                exp.status = "RENDERING"
                exp.encoder = encoder_name
                exp.progress_percent = 0.0
                exp.started_at = now_start
            if job:
                job.status = "PROCESSING"
                job.progress_percent = 0.0
                job.current_step = f"Burning subtitles ({encoder_name})"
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

        # Validate rendered temporary file via FFprobe BEFORE atomic move
        output_probe = await validate_burned_export_output(
            file_path=temp_path,
            expected_duration_seconds=source_probe.duration_seconds,
            expected_width=source_probe.width,
            expected_height=source_probe.height,
            expect_audio=bool(source_probe.audio_codec),
            duration_tolerance_seconds=DEFAULT_DURATION_TOLERANCE_SECONDS,
        )
        if not output_probe.valid:
            _cleanup_file(temp_path)
            await _mark_burn_records_failed(
                proc_job_id,
                export_id,
                f"Export validation failed: {output_probe.error_message}",
            )
            return

        _atomic_promote_file(temp_path, final_path)
        elapsed_seconds = round(max(0.01, time.monotonic() - start_wall), 2)
        final_size = final_path.stat().st_size if final_path.exists() else output_probe.file_size_bytes
        completed_at = datetime.now(timezone.utc)

        async with AsyncSessionLocal() as session:
            exp = (await session.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
            job = (await session.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
            if exp:
                exp.status = "COMPLETED"
                exp.progress_percent = 100.0
                exp.encoder = encoder_name
                exp.file_size_bytes = final_size
                exp.render_time_seconds = elapsed_seconds
                exp.resolution = f"{output_probe.width}x{output_probe.height}"
                exp.fps = output_probe.fps or target_fps
                exp.process_pid = None
                exp.completed_at = completed_at
            if job:
                job.status = "COMPLETED"
                job.progress_percent = 100.0
                job.current_step = "Completed"
                job.process_pid = None
                job.completed_at = completed_at
            await session.commit()

        logger.info(
            "Completed subtitle burn-in export=%s encoder=%s elapsed=%.2fs size=%d bytes",
            export_id,
            encoder_name,
            elapsed_seconds,
            final_size,
        )

    except asyncio.CancelledError:
        _cleanup_file(temp_path)
        await _mark_burn_records_cancelled(proc_job_id, export_id, "Worker task cancelled.")
        raise
    except Exception as exc:
        logger.exception("Unexpected error during subtitle burn-in export=%s", export_id)
        _cleanup_file(temp_path)
        await _mark_burn_records_failed(proc_job_id, export_id, f"Unexpected burn-in error: {exc}")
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


async def _terminate_active_process(export_id: str) -> None:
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
    _cleanup_file(_active_burn_temp_files.get(export_id))


async def mark_queued_burn_in_cancelled(proc_job_id: str, db: AsyncSession) -> None:
    """Synchronizes matching ExportJob when a queued SUBTITLE_BURN_IN ProcessingJob is cancelled."""
    _cancelled_proc_job_ids.add(proc_job_id)
    job_res = await db.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))
    job = job_res.scalar_one_or_none()
    if not job:
        return
    # Match export_id embedded in current_step if queued
    match = re.search(r"\(([a-f0-9-]{8})\)", job.current_step or "")
    exp_stmt = select(ExportJob).where(
        ExportJob.video_id == job.video_id,
        ExportJob.status.in_(ACTIVE_EXPORT_STATUSES),
    )
    if match:
        prefix = match.group(1)
        exp_stmt = exp_stmt.where(ExportJob.id.startswith(prefix))
    exp = (await db.execute(exp_stmt)).scalar_one_or_none()
    if exp:
        _cancelled_export_ids.add(exp.id)
        exp.status = "CANCELLED"
        exp.error_message = "Job was cancelled by user while waiting in queue."
        exp.process_pid = None
        exp.completed_at = datetime.now(timezone.utc)


async def cancel_burn_in_by_job_id(proc_job_id: str, db: AsyncSession) -> bool:
    """Cancels an active SUBTITLE_BURN_IN ProcessingJob and its linked ExportJob."""
    _cancelled_proc_job_ids.add(proc_job_id)
    export_id = _active_proc_job_to_export.get(proc_job_id)
    if export_id:
        _cancelled_export_ids.add(export_id)
        await _terminate_active_process(export_id)

    now = datetime.now(timezone.utc)
    job = (await db.execute(select(ProcessingJob).where(ProcessingJob.id == proc_job_id))).scalar_one_or_none()
    if job and job.status not in TERMINAL_EXPORT_STATUSES:
        job.status = "CANCELLED"
        job.current_step = "Cancelled by user"
        job.error_message = "Cancelled by user."
        job.process_pid = None
        job.completed_at = now

    if export_id:
        exp = (await db.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
        if exp and exp.status not in TERMINAL_EXPORT_STATUSES:
            exp.status = "CANCELLED"
            exp.error_message = "Cancelled by user."
            exp.process_pid = None
            exp.completed_at = now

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
    proc_job_id = _active_export_to_proc_job.get(export_id)

    if not proc_job_id:
        # Look up matching queued SUBTITLE_BURN_IN ProcessingJob by video_id + short id marker
        jobs = (
            await db.execute(
                select(ProcessingJob).where(
                    ProcessingJob.video_id == exp.video_id,
                    ProcessingJob.job_type == JOB_TYPE_SUBTITLE_BURN_IN,
                    ProcessingJob.status.in_(("QUEUED", "PROCESSING")),
                )
            )
        ).scalars().all()
        short = export_id[:8]
        for candidate in jobs:
            if short in (candidate.current_step or ""):
                proc_job_id = candidate.id
                break

    if proc_job_id:
        _cancelled_proc_job_ids.add(proc_job_id)
        try:
            await job_queue.cancel_job(proc_job_id, db)
        except (NotFoundError, ConflictError):
            pass

    if export_id in _active_burn_processes:
        await _terminate_active_process(export_id)

    await db.refresh(exp)
    if exp.status not in TERMINAL_EXPORT_STATUSES:
        exp.status = "CANCELLED"
        exp.error_message = "Cancelled by user."
        exp.process_pid = None
        exp.completed_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(exp)

    return exp
