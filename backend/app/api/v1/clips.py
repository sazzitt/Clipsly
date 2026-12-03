import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.dependencies import get_database
from backend.app.core.config import settings
from backend.app.core.exceptions import (
    AppException,
    ConflictError,
    InvalidFileFormatError,
    NotFoundError,
    NotImplementedFeatureError,
    ValidationError,
)
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.video import Video
from backend.app.schemas.common import PaginatedResponse
from backend.app.services.clip_generation import (
    execute_clip_generation,
    normalize_conversion_mode,
    validate_conversion_mode,
)
from backend.app.services.queue import job_queue
from backend.app.services.subtitles import (
    AssDocumentError,
    SubtitleEventCreateRequest,
    SubtitleEventSplitRequest,
    SubtitleEventUpdateRequest,
    SubtitleEventsBatchUpdateRequest,
    SubtitleEventsMergeRequest,
    SubtitleGenerateRequest,
    SubtitleStyleValidationError,
    SubtitleTrackResponse,
    SubtitleValidationError,
    batch_update_subtitle_events,
    compile_and_save_ass_for_clip,
    create_subtitle_event,
    create_subtitle_track_for_clip,
    delete_subtitle_event,
    font_manager,
    get_active_subtitle_track_for_clip,
    get_preset,
    merge_subtitle_events,
    read_ass_file,
    resolve_style,
    split_subtitle_event,
    update_subtitle_event,
    validate_custom_overrides,
)
from backend.app.api.v1.exports import ClipExportRenderOptions, trigger_clip_burn_in_export
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.services.subtitles.ass_storage import delete_ass_file
from backend.app.services.subtitles.burn_service import redact_host_paths, sanitize_filename_slug

router = APIRouter(prefix="/clips", tags=["Clips"])


class CreateClipRequest(BaseModel):
    video_id: str = Field(..., description="Parent Video UUID")
    highlight_id: Optional[str] = Field(None, description="Optional source Highlight UUID")
    title: str = Field("Untitled Clip", min_length=1, max_length=255)
    start_ms: int = Field(..., ge=0, description="Start timestamp in milliseconds")
    end_ms: int = Field(..., description="End timestamp in milliseconds")
    aspect_ratio_mode: str = Field("BLUR_PAD", description="CROP_CENTER, BLUR_PAD, FIT_LETTERBOX, AUTO_TRACK")
    subtitle_enabled: bool = Field(True)
    subtitle_style_preset: str = Field("KARAOKE_AMBER")
    subtitle_font_family: str = Field("Montserrat")
    subtitle_font_size: int = Field(24, ge=10, le=72)
    subtitle_primary_color: str = Field("#FFFFFF")
    subtitle_highlight_color: str = Field("#FFD700")
    subtitle_outline_color: str = Field("#000000")
    subtitle_outline_width: int = Field(3, ge=0, le=10)
    subtitle_vertical_position: str = Field("BOTTOM")
    custom_subtitle_text: Optional[str] = Field(None)


class GenerateClipRequest(BaseModel):
    video_id: str = Field(..., description="Parent Video UUID")
    highlight_id: Optional[str] = Field(None, description="Optional source Highlight UUID")
    title: Optional[str] = Field("Untitled Clip", min_length=1, max_length=255)
    start_ms: int = Field(..., ge=0, description="Start timestamp in milliseconds")
    end_ms: int = Field(..., description="End timestamp in milliseconds")
    aspect_ratio_mode: Optional[str] = Field(None, description="Aspect ratio conversion mode")
    conversion_mode: Optional[str] = Field("BLUR_PAD", description="BLUR_PAD, CROP_CENTER, or FIT_LETTERBOX")
    target_width: int = Field(1080, ge=360, le=3840)
    target_height: int = Field(1920, ge=640, le=3840)
    target_fps: float = Field(30.0, ge=15.0, le=60.0)
    force_cpu: bool = Field(False, description="Force CPU libx264 encoding")


class RenderClipRequest(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    start_ms: Optional[int] = Field(None, ge=0)
    end_ms: Optional[int] = Field(None)
    aspect_ratio_mode: Optional[str] = Field(None)
    conversion_mode: Optional[str] = Field(None)
    target_width: Optional[int] = Field(None, ge=360, le=3840)
    target_height: Optional[int] = Field(None, ge=640, le=3840)
    target_fps: Optional[float] = Field(None, ge=15.0, le=60.0)
    force_cpu: bool = Field(False, description="Force CPU libx264 encoding")


class UpdateClipRequest(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    start_ms: Optional[int] = Field(None, ge=0)
    end_ms: Optional[int] = Field(None)
    aspect_ratio_mode: Optional[str] = Field(None)
    conversion_mode: Optional[str] = Field(None)
    subtitle_enabled: Optional[bool] = Field(None)
    subtitle_style_preset: Optional[str] = Field(None)
    subtitle_font_family: Optional[str] = Field(None)
    subtitle_font_size: Optional[int] = Field(None, ge=10, le=72)
    subtitle_primary_color: Optional[str] = Field(None)
    subtitle_highlight_color: Optional[str] = Field(None)
    subtitle_outline_color: Optional[str] = Field(None)
    subtitle_outline_width: Optional[int] = Field(None, ge=0, le=10)
    subtitle_vertical_position: Optional[str] = Field(None)
    custom_subtitle_text: Optional[str] = Field(None)
    status: Optional[str] = Field(None)


class SubtitleStyleUpdateRequest(BaseModel):
    """Payload to update subtitle preset or custom style overrides."""
    preset_name: Optional[str] = Field(None, description="Preset identifier (e.g. KARAOKE_AMBER)")
    custom_style_overrides: Optional[Dict[str, Any]] = Field(None, description="Custom style overrides dictionary")
    recompile: bool = Field(True, description="Whether to recompile ASS file immediately")


class SubtitleStyleConfigResponse(BaseModel):
    """Subtitle styling configuration response."""
    clip_id: str
    track_id: str
    preset_name: str
    custom_style_overrides: Optional[Dict[str, Any]] = None
    resolved_style: Dict[str, Any]
    resolved_font: str
    is_font_fallback: bool


def _validate_clip_timing_against_video(
    start_ms: int,
    end_ms: int,
    video: Optional[Video] = None,
) -> int:
    """Validates clip start/end timestamps against minimum duration and source video duration."""
    if start_ms < 0:
        raise ValidationError("Clip start_ms cannot be negative.")
    if end_ms <= start_ms:
        raise ValidationError("Clip end_ms must be greater than start_ms.")

    duration_ms = end_ms - start_ms
    if duration_ms < 5000:
        raise ValidationError("Clip duration must be at least 5000 milliseconds (5.0s).")

    if video is not None and video.duration_seconds and video.duration_seconds > 0:
        max_end_ms = int(round(video.duration_seconds * 1000))
        if end_ms > max_end_ms:
            raise ValidationError(
                f"Clip end_ms ({end_ms}) exceeds source video duration ({max_end_ms} ms)."
            )

    return duration_ms


def _parse_strict_conversion_mode(raw_mode: Optional[str]) -> Optional[str]:
    """Validates and normalizes conversion_mode, rejecting unknown modes with ValidationError."""
    if raw_mode is None:
        return None
    try:
        return validate_conversion_mode(raw_mode)
    except ValueError as exc:
        raise ValidationError(str(exc))


VALID_CLIP_STATUSES = {"DRAFT", "QUEUED", "PROCESSING", "COMPLETED", "FAILED", "CANCELLED"}


def _resolve_requested_conversion_mode(
    conversion_mode: Optional[str],
    aspect_ratio_mode: Optional[str],
    prefer_aspect_when_unset: bool = False,
) -> Optional[str]:
    """Validates both framing fields if provided and returns canonical conversion mode."""
    parsed_conv = _parse_strict_conversion_mode(conversion_mode)
    parsed_aspect = _parse_strict_conversion_mode(aspect_ratio_mode)
    if parsed_conv is not None and parsed_aspect is not None and parsed_conv != parsed_aspect:
        if prefer_aspect_when_unset:
            return parsed_aspect
        raise ValidationError(
            f"Conflicting conversion_mode ('{parsed_conv}') and aspect_ratio_mode ('{parsed_aspect}')."
        )
    return parsed_conv if parsed_conv is not None else parsed_aspect


async def _ensure_no_active_export(clip_id: str, db: AsyncSession) -> None:
    """Prevents mutating or overwriting clip media while a subtitle burn-in export is queued/rendering."""
    res = await db.execute(
        select(ExportJob.id).where(
            ExportJob.clip_id == clip_id,
            ExportJob.status.in_(["QUEUED", "RENDERING"]),
        )
    )
    if res.scalar_one_or_none():
        raise ConflictError(
            f"Clip '{clip_id}' has an active burn-in export job. Cancel or wait for export completion first."
        )


def _snapshot_legacy_rendered_state(clip: Clip) -> None:
    """Preserves baseline rendered config before mutating timing/framing on an already rendered clip."""
    if clip.status == "COMPLETED" and clip.rendered_start_ms is None:
        clip.rendered_start_ms = clip.start_ms
        clip.rendered_end_ms = clip.end_ms
        clip.rendered_conversion_mode = clip.conversion_mode or clip.aspect_ratio_mode


def _format_public_storage_path(
    raw_path: Optional[str],
    fallback_filename: Optional[str] = None,
) -> Optional[str]:
    """Formats a stored media or ASS path as workspace-relative POSIX without leaking host prefixes."""
    if not raw_path:
        return None
    candidate = Path(raw_path)
    workspace_root = settings.STORAGE_DIR.parent.resolve()
    storage_root = settings.STORAGE_DIR.resolve()
    resolved = candidate.resolve() if candidate.is_absolute() else (workspace_root / candidate).resolve()
    if resolved.is_relative_to(storage_root):
        try:
            return resolved.relative_to(workspace_root).as_posix()
        except ValueError:
            return fallback_filename or resolved.name
    if not candidate.is_absolute():
        return raw_path.replace("\\", "/")
    return fallback_filename or candidate.name


def _serialize_clip(
    clip: Clip,
    video_filename: Optional[str] = None,
    video: Optional[Video] = None,
) -> Dict[str, Any]:
    v_filename = video_filename if video_filename is not None else (video.filename if video else None)
    video_duration_ms = (
        int(round(video.duration_seconds * 1000))
        if (video and video.duration_seconds and video.duration_seconds > 0)
        else None
    )
    source_has_audio = (
        bool(video.audio_codec and video.audio_codec.lower() not in ("none", "unknown", ""))
        if video
        else None
    )
    current_mode = clip.conversion_mode or clip.aspect_ratio_mode
    rendered_start = (
        clip.rendered_start_ms
        if clip.rendered_start_ms is not None
        else (clip.start_ms if clip.status == "COMPLETED" else None)
    )
    rendered_end = (
        clip.rendered_end_ms
        if clip.rendered_end_ms is not None
        else (clip.end_ms if clip.status == "COMPLETED" else None)
    )
    rendered_mode = (
        clip.rendered_conversion_mode
        if clip.rendered_conversion_mode is not None
        else (current_mode if clip.status == "COMPLETED" else None)
    )
    media_needs_rerender = bool(
        clip.rendered_start_ms is not None
        and (
            clip.status != "COMPLETED"
            or clip.rendered_start_ms != clip.start_ms
            or clip.rendered_end_ms != clip.end_ms
            or (clip.rendered_conversion_mode or current_mode) != current_mode
        )
    )
    return {
        "id": clip.id,
        "video_id": clip.video_id,
        "video_filename": v_filename,
        "video_duration_ms": video_duration_ms,
        "source_width": video.width if video else None,
        "source_height": video.height if video else None,
        "source_fps": video.fps if video else None,
        "source_has_audio": source_has_audio,
        "highlight_id": clip.highlight_id,
        "title": clip.title,
        "start_ms": clip.start_ms,
        "end_ms": clip.end_ms,
        "duration_ms": clip.duration_ms,
        "aspect_ratio_mode": clip.aspect_ratio_mode,
        "conversion_mode": current_mode,
        "rendered_start_ms": rendered_start,
        "rendered_end_ms": rendered_end,
        "rendered_conversion_mode": rendered_mode,
        "media_needs_rerender": media_needs_rerender,
        "status": clip.status,
        "output_path": _format_public_storage_path(clip.output_path, fallback_filename=clip.output_filename),
        "output_filename": clip.output_filename,
        "width": clip.width or 1080,
        "height": clip.height or 1920,
        "fps": clip.fps or 30.0,
        "video_codec": clip.video_codec or "h264",
        "audio_codec": clip.audio_codec,
        "file_size_bytes": clip.file_size_bytes,
        "encoding_backend": clip.encoding_backend,
        "error_message": redact_host_paths(clip.error_message) if clip.error_message else None,
        "completed_at": clip.completed_at.isoformat() if clip.completed_at else None,
        "subtitle_enabled": clip.subtitle_enabled,
        "subtitle_style_preset": clip.subtitle_style_preset,
        "subtitle_font_family": clip.subtitle_font_family,
        "subtitle_font_size": clip.subtitle_font_size,
        "subtitle_primary_color": clip.subtitle_primary_color,
        "subtitle_highlight_color": clip.subtitle_highlight_color,
        "subtitle_outline_color": clip.subtitle_outline_color,
        "subtitle_outline_width": clip.subtitle_outline_width,
        "subtitle_vertical_position": clip.subtitle_vertical_position,
        "custom_subtitle_text": clip.custom_subtitle_text,
        "created_at": clip.created_at.isoformat() if clip.created_at else None,
        "updated_at": clip.updated_at.isoformat() if clip.updated_at else None,
    }


async def _enqueue_clip_generation(
    db: AsyncSession,
    clip: Clip,
    video: Video,
    target_width: int = 1080,
    target_height: int = 1920,
    target_fps: float = 30.0,
    force_cpu: bool = False,
) -> ProcessingJob:
    """Creates a sequential ProcessingJob and dispatches execute_clip_generation."""
    job = ProcessingJob(
        video_id=video.id,
        job_type="CLIP_GENERATION",
        status="QUEUED",
        progress_percent=0.0,
        current_step="Queued for clip generation",
    )
    db.add(job)
    await db.commit()
    await db.refresh(clip)
    await db.refresh(job)

    req_dict = {
        "video_id": video.id,
        "highlight_id": clip.highlight_id,
        "title": clip.title,
        "start_ms": clip.start_ms,
        "end_ms": clip.end_ms,
        "aspect_ratio_mode": clip.aspect_ratio_mode,
        "conversion_mode": clip.conversion_mode or clip.aspect_ratio_mode,
        "target_width": target_width,
        "target_height": target_height,
        "target_fps": target_fps,
    }
    await job_queue.submit_job(
        job_id=job.id,
        video_id=video.id,
        handler=execute_clip_generation,
        job_args=(job.id, clip.id, req_dict, force_cpu),
    )
    return job


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    summary="Create Clip",
    description="Creates a new customized clip draft from timestamps or an approved highlight."
)
async def create_clip(
    payload: CreateClipRequest,
    db: AsyncSession = Depends(get_database)
):
    """Creates a new clip record."""
    clean_title = (payload.title or "").strip()
    if not clean_title:
        raise ValidationError("Clip title cannot be blank.")

    _validate_clip_timing_against_video(payload.start_ms, payload.end_ms, video=None)

    # Verify video existence
    v_stmt = select(Video).where(Video.id == payload.video_id)
    v_result = await db.execute(v_stmt)
    video = v_result.scalar_one_or_none()
    if not video:
        raise NotFoundError(f"Source video '{payload.video_id}' was not found.")

    duration_ms = _validate_clip_timing_against_video(payload.start_ms, payload.end_ms, video=video)

    mode = _parse_strict_conversion_mode(payload.aspect_ratio_mode) or "BLUR_PAD"
    clip = Clip(
        video_id=payload.video_id,
        highlight_id=payload.highlight_id,
        title=clean_title,
        start_ms=payload.start_ms,
        end_ms=payload.end_ms,
        duration_ms=duration_ms,
        aspect_ratio_mode=mode,
        conversion_mode=mode,
        subtitle_enabled=payload.subtitle_enabled,
        subtitle_style_preset=payload.subtitle_style_preset,
        subtitle_font_family=payload.subtitle_font_family,
        subtitle_font_size=payload.subtitle_font_size,
        subtitle_primary_color=payload.subtitle_primary_color,
        subtitle_highlight_color=payload.subtitle_highlight_color,
        subtitle_outline_color=payload.subtitle_outline_color,
        subtitle_outline_width=payload.subtitle_outline_width,
        subtitle_vertical_position=payload.subtitle_vertical_position,
        custom_subtitle_text=payload.custom_subtitle_text,
        status="DRAFT",
    )
    db.add(clip)
    await db.commit()
    await db.refresh(clip)

    return _serialize_clip(clip, video=video)


@router.post(
    "/generate",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate 9:16 Vertical Clip",
    description="Submits a background job to slice and convert a video highlight into a vertical 9:16 MP4 clip."
)
async def generate_clip(
    payload: GenerateClipRequest,
    db: AsyncSession = Depends(get_database)
):
    """Initiates automatic 9:16 clip generation via the sequential JobQueueManager."""
    clean_title = (payload.title or "Untitled Clip").strip()
    if not clean_title:
        raise ValidationError("Clip title cannot be blank.")

    _validate_clip_timing_against_video(payload.start_ms, payload.end_ms, video=None)

    # Verify video existence
    v_stmt = select(Video).where(Video.id == payload.video_id)
    v_result = await db.execute(v_stmt)
    video = v_result.scalar_one_or_none()
    if not video:
        raise NotFoundError(f"Source video '{payload.video_id}' was not found.")

    duration_ms = _validate_clip_timing_against_video(payload.start_ms, payload.end_ms, video=video)

    # Check if a job is already queued or executing for this video
    if job_queue.is_video_active(payload.video_id):
        raise ConflictError(
            f"A processing job is already queued or executing for video '{payload.video_id}'.",
            details={"video_id": payload.video_id},
        )

    mode = (
        _resolve_requested_conversion_mode(
            payload.conversion_mode,
            payload.aspect_ratio_mode,
            prefer_aspect_when_unset="conversion_mode" not in payload.model_fields_set,
        )
        or normalize_conversion_mode(None)
    )

    clip = Clip(
        video_id=payload.video_id,
        highlight_id=payload.highlight_id,
        title=clean_title,
        start_ms=payload.start_ms,
        end_ms=payload.end_ms,
        duration_ms=duration_ms,
        aspect_ratio_mode=mode,
        conversion_mode=mode,
        status="QUEUED",
    )
    db.add(clip)
    await db.flush()

    job = await _enqueue_clip_generation(
        db=db,
        clip=clip,
        video=video,
        target_width=payload.target_width,
        target_height=payload.target_height,
        target_fps=payload.target_fps,
        force_cpu=payload.force_cpu,
    )

    return {
        "job_id": job.id,
        "clip_id": clip.id,
        "video_id": payload.video_id,
        "status": "QUEUED",
        "message": "Clip generation job successfully enqueued.",
        "clip": _serialize_clip(clip, video=video),
    }


@router.post(
    "/{clip_id}/render",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Re-Render Existing Clip 9:16 MP4",
    description="Applies configuration updates in place and renders the vertical 9:16 MP4 for an existing clip without duplicating records.",
)
async def render_existing_clip(
    clip_id: str,
    payload: Optional[RenderClipRequest] = Body(default=None),
    db: AsyncSession = Depends(get_database),
):
    """Applies optional boundary/framing updates and queues in-place 9:16 MP4 rendering."""
    stmt = (
        select(Clip, Video)
        .outerjoin(Video, Clip.video_id == Video.id)
        .where(Clip.id == clip_id)
    )
    row = (await db.execute(stmt)).first()
    if not row:
        raise NotFoundError(f"Clip with id '{clip_id}' was not found.")

    clip, video = row
    if not video:
        raise NotFoundError(f"Source video '{clip.video_id}' for clip '{clip_id}' was not found.")

    if clip.status in ("QUEUED", "PROCESSING") or job_queue.is_video_active(video.id):
        raise ConflictError(
            f"A processing job is already queued or executing for video '{video.id}'.",
            details={"video_id": video.id, "clip_id": clip.id},
        )

    await _ensure_no_active_export(clip.id, db)

    opts = payload or RenderClipRequest()
    if opts.title is not None:
        clean_title = opts.title.strip()
        if not clean_title:
            raise ValidationError("Clip title cannot be blank.")
        clip.title = clean_title

    new_start = opts.start_ms if opts.start_ms is not None else clip.start_ms
    new_end = opts.end_ms if opts.end_ms is not None else clip.end_ms
    duration_ms = _validate_clip_timing_against_video(new_start, new_end, video=video)

    resolved_mode = _resolve_requested_conversion_mode(
        opts.conversion_mode,
        opts.aspect_ratio_mode,
    )

    _snapshot_legacy_rendered_state(clip)

    clip.start_ms = new_start
    clip.end_ms = new_end
    clip.duration_ms = duration_ms
    if resolved_mode is not None:
        clip.aspect_ratio_mode = resolved_mode
        clip.conversion_mode = resolved_mode
    clip.status = "QUEUED"
    clip.error_message = None

    job = await _enqueue_clip_generation(
        db=db,
        clip=clip,
        video=video,
        target_width=opts.target_width or (clip.width or 1080),
        target_height=opts.target_height or (clip.height or 1920),
        target_fps=opts.target_fps or (clip.fps or 30.0),
        force_cpu=opts.force_cpu,
    )

    return {
        "job_id": job.id,
        "clip_id": clip.id,
        "video_id": video.id,
        "status": "QUEUED",
        "message": "Clip re-render job successfully enqueued.",
        "clip": _serialize_clip(clip, video=video),
    }


@router.post(
    "/{clip_id}/export",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Burn Subtitles & Render Export MP4",
    description="Validates clip + compiled ASS subtitle track and queues sequential FFmpeg subtitle burn-in export."
)
async def export_clip_with_subtitles(
    clip_id: str,
    payload: Optional[ClipExportRenderOptions] = Body(default=None),
    db: AsyncSession = Depends(get_database)
):
    """Triggers final MP4 rendering with permanently burned ASS subtitles for a completed clip."""
    options = payload or ClipExportRenderOptions()
    return await trigger_clip_burn_in_export(
        clip_id=clip_id,
        force_cpu=options.force_cpu,
        db=db,
    )


@router.get(
    "",
    response_model=PaginatedResponse[Dict[str, Any]],
    status_code=status.HTTP_200_OK,
    summary="List Clips",
    description="Retrieves a paginated list of clips with search, status filtering, and sorting."
)
async def list_clips(
    video_id: Optional[str] = Query(None, description="Filter clips by video UUID"),
    clip_status: Optional[str] = Query(None, alias="status", description="Filter clips by status"),
    search: Optional[str] = Query(None, description="Search clips by title"),
    sort_by: str = Query("created_at", description="Field to sort by: created_at, title, duration_ms, start_ms"),
    order: str = Query("desc", description="Sort order: asc or desc"),
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    db: AsyncSession = Depends(get_database)
):
    """Lists clips from the database with filtering and search."""
    offset = (page - 1) * limit
    filters = []

    if video_id:
        filters.append(Clip.video_id == video_id)
    if clip_status and clip_status.strip() and clip_status.upper() != "ALL":
        filters.append(Clip.status == clip_status.strip().upper())
    if search:
        filters.append(Clip.title.ilike(f"%{search.strip()}%"))

    count_stmt = select(func.count(Clip.id)).where(*filters)
    total_result = await db.execute(count_stmt)
    total = total_result.scalar_one()

    sort_mapping = {
        "created_at": Clip.created_at,
        "title": Clip.title,
        "duration_ms": Clip.duration_ms,
        "start_ms": Clip.start_ms,
        "status": Clip.status,
    }
    sort_column = sort_mapping.get(sort_by, Clip.created_at)
    order_clause = sort_column.asc() if order.lower() == "asc" else sort_column.desc()

    stmt = (
        select(Clip, Video)
        .outerjoin(Video, Clip.video_id == Video.id)
        .where(*filters)
        .order_by(order_clause)
        .offset(offset)
        .limit(limit)
    )
    result = await db.execute(stmt)
    rows = result.all()

    items = [_serialize_clip(clip, video=video) for clip, video in rows]
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{clip_id}",
    status_code=status.HTTP_200_OK,
    summary="Get Clip Details",
    description="Retrieves full timeline and subtitle styling configuration for a clip."
)
async def get_clip(
    clip_id: str,
    db: AsyncSession = Depends(get_database)
):
    """Retrieves single clip by ID."""
    stmt = (
        select(Clip, Video)
        .outerjoin(Video, Clip.video_id == Video.id)
        .where(Clip.id == clip_id)
    )
    result = await db.execute(stmt)
    row = result.first()

    if not row:
        raise NotFoundError(f"Clip with id '{clip_id}' was not found.")

    clip, video = row
    return _serialize_clip(clip, video=video)


@router.get(
    "/{clip_id}/stream",
    summary="Stream Clip Video (RFC 9110 HTTP Range)",
    description="Streams generated 9:16 vertical MP4 video clip supporting byte ranges for seeking in browsers."
)
async def stream_clip(
    clip_id: str,
    request: Request,
    db: AsyncSession = Depends(get_database)
):
    """Streams generated 9:16 vertical MP4 video clip supporting HTTP Range headers."""
    stmt = select(Clip).where(Clip.id == clip_id)
    res = await db.execute(stmt)
    clip = res.scalar_one_or_none()

    if not clip:
        raise NotFoundError(f"Clip with id '{clip_id}' was not found.")

    if not clip.output_path:
        raise NotFoundError(f"Clip '{clip_id}' has not been generated yet or has no output file.")

    file_path = Path(clip.output_path)
    if not file_path.is_absolute():
        file_path = settings.STORAGE_DIR.parent / clip.output_path

    resolved_path = file_path.resolve()
    if not resolved_path.is_relative_to(settings.STORAGE_DIR.resolve()):
        raise AppException(status_code=400, detail="Path traversal security violation detected.")

    if not resolved_path.exists():
        raise NotFoundError(f"Physical clip file '{resolved_path.name}' was not found on local storage disk.")

    file_size = resolved_path.stat().st_size
    if file_size == 0:
        raise InvalidFileFormatError("Clip file on disk is empty (0 bytes).")

    media_type = "video/mp4"

    range_header = request.headers.get("range")
    if not range_header or not range_header.startswith("bytes="):
        async def full_stream():
            chunk_size = 128 * 1024
            with open(resolved_path, "rb") as f:
                while chunk := f.read(chunk_size):
                    yield chunk

        headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(file_size),
            "Content-Type": media_type,
        }
        return StreamingResponse(full_stream(), status_code=status.HTTP_200_OK, headers=headers, media_type=media_type)

    range_val = range_header.replace("bytes=", "").strip()
    try:
        if "-" not in range_val:
            return Response(
                status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
                headers={"Content-Range": f"bytes */{file_size}"}
            )

        parts = range_val.split("-", 1)
        if parts[0] == "":
            suffix_len = int(parts[1])
            if suffix_len == 0:
                start_byte = file_size
            else:
                start_byte = max(0, file_size - suffix_len)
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
                headers={"Content-Range": f"bytes */{file_size}"}
            )

        content_length = (end_byte - start_byte) + 1

        async def range_stream():
            chunk_size = 128 * 1024
            with open(resolved_path, "rb") as f:
                f.seek(start_byte)
                bytes_left = content_length
                while bytes_left > 0:
                    read_amount = min(chunk_size, bytes_left)
                    data = f.read(read_amount)
                    if not data:
                        break
                    bytes_left -= len(data)
                    yield data

        headers = {
            "Content-Range": f"bytes {start_byte}-{end_byte}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(content_length),
            "Content-Type": media_type,
        }
        return StreamingResponse(range_stream(), status_code=status.HTTP_206_PARTIAL_CONTENT, headers=headers, media_type=media_type)

    except (ValueError, IndexError):
        return Response(
            status_code=status.HTTP_416_RANGE_NOT_SATISFIABLE,
            headers={"Content-Range": f"bytes */{file_size}"}
        )


@router.get(
    "/{clip_id}/download",
    summary="Download Clip MP4",
    description="Downloads the generated 9:16 MP4 video clip as a file attachment."
)
async def download_clip(
    clip_id: str,
    db: AsyncSession = Depends(get_database)
):
    """Downloads the generated clip MP4 file."""
    stmt = select(Clip).where(Clip.id == clip_id)
    res = await db.execute(stmt)
    clip = res.scalar_one_or_none()

    if not clip:
        raise NotFoundError(f"Clip with id '{clip_id}' was not found.")

    if not clip.output_path:
        raise NotFoundError(f"Clip '{clip_id}' has not been generated yet.")

    file_path = Path(clip.output_path)
    if not file_path.is_absolute():
        file_path = settings.STORAGE_DIR.parent / clip.output_path

    resolved_path = file_path.resolve()
    if not resolved_path.is_relative_to(settings.STORAGE_DIR.resolve()):
        raise AppException(status_code=400, detail="Path traversal security violation detected.")

    if not resolved_path.exists():
        raise NotFoundError(f"Physical clip file '{resolved_path.name}' was not found on disk.")

    raw_download_name = clip.output_filename or f"{sanitize_filename_slug(clip.title)}_{clip.id[:8]}.mp4"
    download_filename = Path(raw_download_name.replace("\\", "/")).name
    if not download_filename.endswith(".mp4"):
        download_filename = f"{download_filename}.mp4"

    return FileResponse(
        path=str(resolved_path),
        filename=download_filename,
        media_type="video/mp4",
    )


@router.post(
    "/{clip_id}/cancel",
    status_code=status.HTTP_200_OK,
    summary="Cancel Clip Generation",
    description="Cancels an active or queued clip generation job and safely releases resources."
)
async def cancel_clip(
    clip_id: str,
    db: AsyncSession = Depends(get_database)
):
    """Cancels a queued or executing clip generation task."""
    stmt = select(Clip).where(Clip.id == clip_id)
    res = await db.execute(stmt)
    clip = res.scalar_one_or_none()

    if not clip:
        raise NotFoundError(f"Clip with id '{clip_id}' was not found.")

    if clip.status in ("COMPLETED", "FAILED", "CANCELLED"):
        raise ConflictError(f"Clip '{clip_id}' is already in terminal state '{clip.status}'.")

    # Find associated ProcessingJob
    j_stmt = (
        select(ProcessingJob)
        .where(
            ProcessingJob.video_id == clip.video_id,
            ProcessingJob.job_type == "CLIP_GENERATION",
            ProcessingJob.status.in_(["QUEUED", "PROCESSING"]),
        )
        .order_by(ProcessingJob.created_at.desc())
    )
    j_res = await db.execute(j_stmt)
    job = j_res.scalar_one_or_none()

    if job:
        await job_queue.cancel_job(job.id, db)

    clip.status = "CANCELLED"
    clip.error_message = "Generation cancelled by user."
    await db.commit()
    await db.refresh(clip)
    return {"success": True, "id": clip_id, "status": clip.status}


@router.patch(
    "/{clip_id}",
    status_code=status.HTTP_200_OK,
    summary="Update Clip",
    description="Modifies clip timestamps, title, aspect ratio mode, or subtitle configuration."
)
async def update_clip(
    clip_id: str,
    payload: UpdateClipRequest,
    db: AsyncSession = Depends(get_database)
):
    """Updates clip configuration."""
    stmt = (
        select(Clip, Video)
        .outerjoin(Video, Clip.video_id == Video.id)
        .where(Clip.id == clip_id)
    )
    row = (await db.execute(stmt)).first()

    if not row:
        raise NotFoundError(f"Clip with id '{clip_id}' was not found.")

    clip, video = row

    if clip.status in ("QUEUED", "PROCESSING"):
        raise ConflictError(f"Cannot modify clip '{clip_id}' while status is '{clip.status}'.")

    if payload.title is not None:
        clean_title = payload.title.strip()
        if not clean_title:
            raise ValidationError("Clip title cannot be blank.")
    else:
        clean_title = None

    new_start = payload.start_ms if payload.start_ms is not None else clip.start_ms
    new_end = payload.end_ms if payload.end_ms is not None else clip.end_ms
    duration_ms = _validate_clip_timing_against_video(new_start, new_end, video=video)

    resolved_mode = _resolve_requested_conversion_mode(
        payload.conversion_mode,
        payload.aspect_ratio_mode,
    )

    current_mode = clip.conversion_mode or clip.aspect_ratio_mode
    structural_change = (
        new_start != clip.start_ms
        or new_end != clip.end_ms
        or (resolved_mode is not None and resolved_mode != current_mode)
    )

    if structural_change:
        await _ensure_no_active_export(clip.id, db)
        _snapshot_legacy_rendered_state(clip)

    clip.start_ms = new_start
    clip.end_ms = new_end
    clip.duration_ms = duration_ms
    if clean_title is not None:
        clip.title = clean_title
    if resolved_mode is not None:
        clip.aspect_ratio_mode = resolved_mode
        clip.conversion_mode = resolved_mode

    if payload.status is not None:
        normalized_status = payload.status.strip().upper()
        if normalized_status not in VALID_CLIP_STATUSES:
            raise ValidationError(
                f"Invalid clip status '{payload.status}'. Allowed: {', '.join(sorted(VALID_CLIP_STATUSES))}."
            )
        if normalized_status == "COMPLETED" and not clip.output_path:
            raise ValidationError("Cannot mark clip COMPLETED before an output video file is rendered.")
        payload.status = normalized_status

    update_fields = [
        "subtitle_enabled", "subtitle_style_preset",
        "subtitle_font_family", "subtitle_font_size", "subtitle_primary_color",
        "subtitle_highlight_color", "subtitle_outline_color", "subtitle_outline_width",
        "subtitle_vertical_position", "custom_subtitle_text", "status"
    ]
    for field in update_fields:
        val = getattr(payload, field, None)
        if val is not None:
            setattr(clip, field, val)

    await db.commit()
    await db.refresh(clip)

    return _serialize_clip(clip, video=video)


@router.delete(
    "/{clip_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete Clip",
    description="Deletes a clip, its disk asset in storage/clips/, and related export records."
)
async def delete_clip(
    clip_id: str,
    db: AsyncSession = Depends(get_database)
):
    """Deletes a clip record and removes its physical file from disk."""
    stmt = select(Clip).where(Clip.id == clip_id)
    result = await db.execute(stmt)
    clip = result.scalar_one_or_none()

    if not clip:
        raise NotFoundError(f"Clip with id '{clip_id}' was not found.")

    # Delete physical video file only if strictly contained within STORAGE_DIR
    if clip.output_path:
        storage_root = settings.STORAGE_DIR.resolve()
        file_path = Path(clip.output_path)
        if not file_path.is_absolute():
            file_path = settings.STORAGE_DIR.parent / clip.output_path
        try:
            resolved_path = file_path.resolve()
            if resolved_path.is_relative_to(storage_root) and resolved_path.is_file():
                resolved_path.unlink()
        except OSError:
            pass

    try:
        delete_ass_file(clip_id)
    except Exception:
        pass

    await db.delete(clip)
    await db.commit()
    return {"success": True, "id": clip_id}


def _serialize_subtitle_track(track: SubtitleTrack) -> Dict[str, Any]:
    events_data = []
    needs_review_count = 0
    if track.events:
        for ev in track.events:
            words = []
            if ev.words_json:
                try:
                    words = json.loads(ev.words_json)
                except Exception:
                    words = []
            ev_review = bool(getattr(ev, "needs_review", False))
            if ev_review:
                needs_review_count += 1
            events_data.append({
                "id": ev.id,
                "sequence_index": ev.sequence_index,
                "start_ms": ev.start_ms,
                "end_ms": ev.end_ms,
                "text": ev.text,
                "original_text": getattr(ev, "original_text", None),
                "words": words,
                "style_name": ev.style_name,
                "is_modified": ev.is_modified,
                "needs_review": ev_review,
                "review_reason": getattr(ev, "review_reason", None),
            })
    overrides = None
    if track.custom_style_overrides:
        try:
            overrides = json.loads(track.custom_style_overrides)
        except Exception:
            overrides = None

    return {
        "id": track.id,
        "clip_id": track.clip_id,
        "transcript_id": track.transcript_id,
        "preset_name": track.preset_name,
        "is_enabled": track.is_enabled,
        "is_active": track.is_active,
        "language": track.language,
        "source_language": getattr(track, "source_language", None),
        "needs_review_count": needs_review_count,
        "ass_file_path": _format_public_storage_path(track.ass_file_path, fallback_filename=f"{track.clip_id}.ass"),
        "compile_status": track.compile_status,
        "custom_style_overrides": overrides,
        "event_count": len(events_data),
        "events": events_data,
        "created_at": track.created_at,
        "updated_at": track.updated_at,
    }


@router.post(
    "/{clip_id}/subtitles/generate",
    status_code=status.HTTP_201_CREATED,
    summary="Generate Subtitle Track for Clip",
    description="Synchronizes transcript words with clip bounds and creates clip-relative subtitle events in DB.",
)
async def generate_clip_subtitles(
    clip_id: str,
    payload: SubtitleGenerateRequest,
    db: AsyncSession = Depends(get_database),
):
    """Generates a SubtitleTrack and SubtitleEvents from active video transcript."""
    # Check if clip exists
    stmt_clip = select(Clip).where(Clip.id == clip_id)
    clip_res = await db.execute(stmt_clip)
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    try:
        track = await create_subtitle_track_for_clip(
            session=db,
            clip_id=clip_id,
            request=payload,
        )
        return _serialize_subtitle_track(track)
    except SubtitleValidationError as e:
        raise ValidationError(str(e))
    except ValueError as e:
        err_msg = str(e)
        if "transcript" in err_msg.lower():
            raise InvalidFileFormatError(err_msg)
        if "clip" in err_msg.lower() and "not found" in err_msg.lower():
            raise NotFoundError(err_msg)
        raise ValidationError(err_msg)


@router.get(
    "/{clip_id}/subtitles",
    status_code=status.HTTP_200_OK,
    summary="Get Subtitle Track for Clip",
    description="Retrieves the active subtitle track and its caption events for a clip.",
)
async def get_active_clip_subtitles(
    clip_id: str,
    db: AsyncSession = Depends(get_database),
):
    """Fetches active subtitle track and events for Studio UI."""
    stmt_clip = select(Clip).where(Clip.id == clip_id)
    clip_res = await db.execute(stmt_clip)
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    track = await get_active_subtitle_track_for_clip(session=db, clip_id=clip_id)
    if not track:
        raise NotFoundError(f"No active subtitle track found for clip '{clip_id}'.")

    return _serialize_subtitle_track(track)


@router.get(
    "/{clip_id}/subtitles.ass",
    summary="Export Subtitles (ASS)",
    description="Generates styled Advanced SubStation Alpha (.ass) subtitle file with word-level karaoke timing.",
)
async def get_clip_subtitles(
    clip_id: str,
    db: AsyncSession = Depends(get_database),
):
    """Returns the compiled .ass subtitle file for the clip's active subtitle track."""
    stmt_clip = select(Clip).where(Clip.id == clip_id)
    clip_res = await db.execute(stmt_clip)
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    track = await get_active_subtitle_track_for_clip(session=db, clip_id=clip_id)
    if not track:
        raise NotFoundError(f"No active subtitle track found for clip '{clip_id}'. Please generate subtitles first.")

    # Check if compiled file exists on disk and track is COMPILED; compile otherwise
    ass_content = read_ass_file(clip_id)
    if not ass_content or track.compile_status != "COMPILED":
        await compile_and_save_ass_for_clip(session=db, clip_id=clip_id)
        ass_content = read_ass_file(clip_id)

    if not ass_content:
        raise AppException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to retrieve or compile ASS subtitle document for clip '{clip_id}'.",
            error_code="SUBTITLE_COMPILATION_FAILED",
        )

    return Response(
        content=ass_content,
        media_type="text/x-ssa; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{clip_id}.ass"'},
    )


@router.get(
    "/{clip_id}/subtitles/style",
    response_model=SubtitleStyleConfigResponse,
    summary="Get Subtitle Style Configuration",
    description="Retrieves the active subtitle styling configuration, resolved visual parameters, and font fallback info.",
)
async def get_clip_subtitle_style(
    clip_id: str,
    db: AsyncSession = Depends(get_database),
):
    """Retrieves active styling configuration and resolved parameters for a clip."""
    stmt_clip = select(Clip).where(Clip.id == clip_id)
    clip_res = await db.execute(stmt_clip)
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    track = await get_active_subtitle_track_for_clip(session=db, clip_id=clip_id)
    if not track:
        raise NotFoundError(f"No active subtitle track found for clip '{clip_id}'. Please generate subtitles first.")

    resolved_style = resolve_style(preset_name=track.preset_name, custom_overrides=track.custom_style_overrides)
    sample_text = " ".join(e.text for e in (track.events or []))
    resolved_font, is_fallback = font_manager.resolve_font_for_text(resolved_style.font_family, sample_text)

    overrides = None
    if track.custom_style_overrides:
        try:
            overrides = json.loads(track.custom_style_overrides)
        except Exception:
            overrides = None

    return SubtitleStyleConfigResponse(
        clip_id=clip_id,
        track_id=track.id,
        preset_name=track.preset_name,
        custom_style_overrides=overrides,
        resolved_style=resolved_style.to_api_dict(),
        resolved_font=resolved_font,
        is_font_fallback=is_fallback,
    )


@router.put(
    "/{clip_id}/subtitles/style",
    response_model=SubtitleStyleConfigResponse,
    summary="Update Subtitle Style",
    description="Updates subtitle preset and/or custom style overrides, validating parameters and recompiling the ASS document.",
)
async def update_clip_subtitle_style(
    clip_id: str,
    payload: SubtitleStyleUpdateRequest,
    db: AsyncSession = Depends(get_database),
):
    """Applies preset change or custom overrides and atomically updates compiled ASS."""
    stmt_clip = select(Clip).where(Clip.id == clip_id)
    clip_res = await db.execute(stmt_clip)
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    track = await get_active_subtitle_track_for_clip(session=db, clip_id=clip_id)
    if not track:
        raise NotFoundError(f"No active subtitle track found for clip '{clip_id}'. Please generate subtitles first.")

    # 1. Validate preset_name if provided
    if payload.preset_name is not None:
        p_name = payload.preset_name.strip().upper()
        if not get_preset(p_name):
            raise ValidationError(
                f"Unknown preset '{payload.preset_name}'. Available: MINIMAL, MODERN, BOLD, KARAOKE_AMBER, PODCAST, CINEMATIC."
            )
        track.preset_name = p_name

    # 2. Validate custom_style_overrides if provided
    if payload.custom_style_overrides is not None:
        try:
            validated_overrides = validate_custom_overrides(payload.custom_style_overrides)
            track.custom_style_overrides = json.dumps(validated_overrides)
        except SubtitleStyleValidationError as e:
            raise ValidationError(f"Invalid subtitle style overrides: {e}")

    await db.commit()

    # 3. Recompile ASS document if requested
    if payload.recompile:
        try:
            await compile_and_save_ass_for_clip(session=db, clip_id=clip_id)
        except Exception as e:
            logger.error("Failed to recompile ASS document for clip %s: %s", clip_id, e)
            raise AppException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Failed to compile ASS subtitle document: {e}",
                error_code="SUBTITLE_COMPILATION_FAILED",
            )

    # 4. Return resolved configuration
    resolved_style = resolve_style(preset_name=track.preset_name, custom_overrides=track.custom_style_overrides)
    sample_text = " ".join(e.text for e in (track.events or []))
    resolved_font, is_fallback = font_manager.resolve_font_for_text(resolved_style.font_family, sample_text)

    overrides = None
    if track.custom_style_overrides:
        try:
            overrides = json.loads(track.custom_style_overrides)
        except Exception:
            overrides = None

    return SubtitleStyleConfigResponse(
        clip_id=clip_id,
        track_id=track.id,
        preset_name=track.preset_name,
        custom_style_overrides=overrides,
        resolved_style=resolved_style.to_api_dict(),
        resolved_font=resolved_font,
        is_font_fallback=is_fallback,
    )


@router.post(
    "/{clip_id}/subtitles/style/reset",
    response_model=SubtitleStyleConfigResponse,
    summary="Reset Subtitle Style Overrides",
    description="Resets custom style overrides to the active preset defaults and recompiles the ASS document.",
)
async def reset_clip_subtitle_style(
    clip_id: str,
    db: AsyncSession = Depends(get_database),
):
    """Resets custom style overrides to active preset defaults."""
    stmt_clip = select(Clip).where(Clip.id == clip_id)
    clip_res = await db.execute(stmt_clip)
    clip = clip_res.scalar_one_or_none()
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    track = await get_active_subtitle_track_for_clip(session=db, clip_id=clip_id)
    if not track:
        raise NotFoundError(f"No active subtitle track found for clip '{clip_id}'. Please generate subtitles first.")

    track.custom_style_overrides = None
    await db.commit()

    try:
        await compile_and_save_ass_for_clip(session=db, clip_id=clip_id)
    except Exception as e:
        logger.error("Failed to recompile ASS document for clip %s on reset: %s", clip_id, e)
        raise AppException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to recompile ASS document on style reset: {e}",
            error_code="SUBTITLE_COMPILATION_FAILED",
        )

    resolved_style = resolve_style(preset_name=track.preset_name, custom_overrides=None)
    sample_text = " ".join(e.text for e in (track.events or []))
    resolved_font, is_fallback = font_manager.resolve_font_for_text(resolved_style.font_family, sample_text)

    return SubtitleStyleConfigResponse(
        clip_id=clip_id,
        track_id=track.id,
        preset_name=track.preset_name,
        custom_style_overrides=None,
        resolved_style=resolved_style.to_api_dict(),
        resolved_font=resolved_font,
        is_font_fallback=is_fallback,
    )


# --- Subtitle Event Interactive Editing Endpoints (Phase 18.5 / 18.5.1) ---

def _handle_subtitle_mutation_error(exc: Exception) -> None:
    """Normalizes domain and compilation errors from subtitle event mutations."""
    if isinstance(exc, AppException):
        raise exc
    if isinstance(exc, SubtitleValidationError):
        raise ValidationError(str(exc))
    if isinstance(exc, (AssDocumentError, OSError, ValueError)):
        raise AppException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Subtitle mutation failed during ASS compilation or persistence: {exc}",
            error_code="SUBTITLE_COMPILATION_FAILED",
        )
    raise exc


@router.post(
    "/{clip_id}/subtitles/events",
    status_code=status.HTTP_201_CREATED,
    summary="Create Subtitle Event",
    description="Appends or inserts a new subtitle event into the active track and recompiles ASS.",
)
async def create_clip_subtitle_event(
    clip_id: str,
    payload: SubtitleEventCreateRequest,
    db: AsyncSession = Depends(get_database),
):
    """Creates a new subtitle event and stages compiled ASS document."""
    try:
        track, _ = await create_subtitle_event(
            session=db,
            clip_id=clip_id,
            start_ms=payload.start_ms,
            end_ms=payload.end_ms,
            text=payload.text,
            style_name=payload.style_name,
            words=payload.words,
            recompile=True,
        )
        return _serialize_subtitle_track(track)
    except Exception as exc:
        _handle_subtitle_mutation_error(exc)


@router.post(
    "/{clip_id}/subtitles/events/merge",
    status_code=status.HTTP_200_OK,
    summary="Merge Adjacent Subtitle Events",
    description="Merges two or more consecutive subtitle events into a single consolidated event.",
)
async def merge_clip_subtitle_events(
    clip_id: str,
    payload: SubtitleEventsMergeRequest,
    db: AsyncSession = Depends(get_database),
):
    """Merges adjacent events and stages compiled ASS document."""
    try:
        track, _ = await merge_subtitle_events(
            session=db,
            clip_id=clip_id,
            event_ids=payload.event_ids,
            recompile=True,
        )
        return _serialize_subtitle_track(track)
    except Exception as exc:
        _handle_subtitle_mutation_error(exc)


@router.put(
    "/{clip_id}/subtitles/events/batch",
    status_code=status.HTTP_200_OK,
    summary="Batch Update Subtitle Events",
    description="Atomically updates or reconciles multiple subtitle events in a single transaction.",
)
async def batch_update_clip_subtitle_events(
    clip_id: str,
    payload: SubtitleEventsBatchUpdateRequest,
    db: AsyncSession = Depends(get_database),
):
    """Updates or reconciles multiple events in a single transaction and stages ASS."""
    try:
        updates = [item.model_dump() for item in payload.events]
        track = await batch_update_subtitle_events(
            session=db,
            clip_id=clip_id,
            event_updates=updates,
            replace_all=payload.replace_all,
            recompile=True,
        )
        return _serialize_subtitle_track(track)
    except Exception as exc:
        _handle_subtitle_mutation_error(exc)


@router.put(
    "/{clip_id}/subtitles/events/{event_id}",
    status_code=status.HTTP_200_OK,
    summary="Update Subtitle Event",
    description="Updates text, timing, or style of an existing subtitle event and recompiles ASS.",
)
async def update_clip_subtitle_event(
    clip_id: str,
    event_id: str,
    payload: SubtitleEventUpdateRequest,
    db: AsyncSession = Depends(get_database),
):
    """Updates a subtitle event and stages compiled ASS document."""
    try:
        track, _ = await update_subtitle_event(
            session=db,
            clip_id=clip_id,
            event_id=event_id,
            text=payload.text,
            start_ms=payload.start_ms,
            end_ms=payload.end_ms,
            style_name=payload.style_name,
            words=payload.words,
            needs_review=payload.needs_review,
            recompile=True,
        )
        return _serialize_subtitle_track(track)
    except Exception as exc:
        _handle_subtitle_mutation_error(exc)


@router.delete(
    "/{clip_id}/subtitles/events/{event_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete Subtitle Event",
    description="Deletes an event from the active subtitle track, re-indexes, and recompiles ASS.",
)
async def delete_clip_subtitle_event(
    clip_id: str,
    event_id: str,
    db: AsyncSession = Depends(get_database),
):
    """Deletes an event and stages compiled ASS document."""
    try:
        track = await delete_subtitle_event(
            session=db,
            clip_id=clip_id,
            event_id=event_id,
            recompile=True,
        )
        return _serialize_subtitle_track(track)
    except Exception as exc:
        _handle_subtitle_mutation_error(exc)


@router.post(
    "/{clip_id}/subtitles/events/{event_id}/split",
    status_code=status.HTTP_200_OK,
    summary="Split Subtitle Event",
    description="Splits an existing event into two consecutive events at the specified timestamp.",
)
async def split_clip_subtitle_event(
    clip_id: str,
    event_id: str,
    payload: SubtitleEventSplitRequest,
    db: AsyncSession = Depends(get_database),
):
    """Splits an event at split_ms and stages compiled ASS document."""
    try:
        track, _, _ = await split_subtitle_event(
            session=db,
            clip_id=clip_id,
            event_id=event_id,
            split_ms=payload.split_ms,
            first_part_text=payload.first_part_text,
            second_part_text=payload.second_part_text,
            recompile=True,
        )
        return _serialize_subtitle_track(track)
    except Exception as exc:
        _handle_subtitle_mutation_error(exc)


