from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import FileResponse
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
)
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.schemas.common import PaginatedResponse
from backend.app.services.subtitles.burn_service import (
    ACTIVE_EXPORT_STATUSES,
    build_mp4_stream_response,
    cancel_burn_in_by_export_id,
    create_and_enqueue_burn_in_job,
    format_public_export_path,
    redact_host_paths,
    resolve_export_disk_path,
)

router = APIRouter(prefix="/exports", tags=["Exports"])


class ExportRenderRequest(BaseModel):
    """Request body for triggering subtitle burn-in MP4 export via /exports."""

    clip_id: str = Field(..., min_length=1, description="Completed Clip UUID to burn subtitles into")
    force_cpu: bool = Field(False, description="Bypass NVENC probe and force CPU libx264 encoding")


class ClipExportRenderOptions(BaseModel):
    """Optional parameters when triggering export via /clips/{clip_id}/export."""

    force_cpu: bool = Field(False, description="Bypass NVENC probe and force CPU libx264 encoding")


def _serialize_export(e: ExportJob, clip_title: Optional[str] = None) -> Dict[str, Any]:
    resolved = resolve_export_disk_path(e.output_path)
    file_exists = bool(
        e.status == "COMPLETED"
        and resolved is not None
        and resolved.is_file()
        and resolved.stat().st_size > 0
    )
    safe_output_path = format_public_export_path(e.output_path, fallback_filename=e.output_filename)
    return {
        "id": e.id,
        "clip_id": e.clip_id,
        "clip_title": clip_title,
        "video_id": e.video_id,
        "output_filename": e.output_filename,
        "output_path": safe_output_path,
        "resolution": e.resolution,
        "fps": e.fps,
        "encoder": e.encoder,
        "render_time_seconds": e.render_time_seconds,
        "file_size_bytes": e.file_size_bytes,
        "status": e.status,
        "progress_percent": e.progress_percent,
        "error_message": redact_host_paths(e.error_message) if e.error_message else None,
        "process_pid": e.process_pid,
        "file_exists": file_exists,
        "started_at": e.started_at.isoformat() if e.started_at else None,
        "completed_at": e.completed_at.isoformat() if e.completed_at else None,
        "created_at": e.created_at.isoformat() if e.created_at else None,
    }


async def trigger_clip_burn_in_export(
    clip_id: str,
    force_cpu: bool,
    db: AsyncSession,
) -> Dict[str, Any]:
    """Shared handler that validates burn-in prerequisites, creates DB records, and enqueues render."""
    proc_job, export_job = await create_and_enqueue_burn_in_job(
        clip_id=clip_id,
        db=db,
        force_cpu=force_cpu,
    )
    clip = (await db.execute(select(Clip).where(Clip.id == export_job.clip_id))).scalar_one_or_none()
    return {
        "job_id": proc_job.id,
        "export_id": export_job.id,
        "clip_id": export_job.clip_id,
        "video_id": export_job.video_id,
        "status": export_job.status,
        "encoder": export_job.encoder,
        "message": "Subtitle burn-in export job successfully enqueued.",
        "export": _serialize_export(export_job, clip_title=clip.title if clip else None),
    }


async def _get_completed_export_file(
    export_id: str,
    db: AsyncSession,
    clip_id: Optional[str] = None,
) -> Tuple[ExportJob, Path]:
    """Loads an export record and validates ownership, COMPLETED status, and safe MP4 file."""
    export_job = (await db.execute(select(ExportJob).where(ExportJob.id == export_id))).scalar_one_or_none()
    if not export_job or (clip_id and export_job.clip_id != clip_id):
        raise NotFoundError(f"Export job with id '{export_id}' was not found.")

    if export_job.status != "COMPLETED":
        raise ConflictError(
            f"Export '{export_id}' is in state '{export_job.status}' and is not ready for playback or download."
        )

    if not export_job.output_path:
        raise NotFoundError(f"Export '{export_id}' has no output file path.")

    resolved_path = resolve_export_disk_path(export_job.output_path)
    if resolved_path is None or not resolved_path.is_relative_to(settings.EXPORT_DIR.resolve()):
        raise AppException(
            status_code=400,
            detail="Path traversal security violation detected.",
            error_code="PATH_TRAVERSAL_DENIED",
        )

    if not resolved_path.is_file():
        raise NotFoundError(f"Rendered export file '{resolved_path.name}' was not found on local storage disk.")

    if resolved_path.stat().st_size == 0:
        raise InvalidFileFormatError("Rendered export MP4 file on disk is empty (0 bytes).")

    return export_job, resolved_path


@router.get(
    "",
    response_model=PaginatedResponse[Dict[str, Any]],
    status_code=status.HTTP_200_OK,
    summary="List Export Jobs",
    description="Retrieves a paginated list of render and export jobs with search, filtering, and sorting."
)
async def list_exports(
    clip_id: Optional[str] = Query(None, description="Filter by Clip UUID"),
    video_id: Optional[str] = Query(None, description="Filter by Video UUID"),
    export_status: Optional[str] = Query(None, alias="status", description="Filter by status (e.g. PENDING, RENDERING, COMPLETED, FAILED)"),
    search: Optional[str] = Query(None, description="Search exports by output filename"),
    sort_by: str = Query("created_at", description="Field to sort by: created_at, output_filename, file_size_bytes, render_time_seconds, status"),
    order: str = Query("desc", description="Sort order: asc or desc"),
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
    db: AsyncSession = Depends(get_database)
):
    """Lists export jobs from the database with filtering and sorting."""
    offset = (page - 1) * limit
    filters = []

    if clip_id:
        filters.append(ExportJob.clip_id == clip_id)
    if video_id:
        filters.append(ExportJob.video_id == video_id)
    if export_status and export_status.strip() and export_status.upper() != "ALL":
        filters.append(ExportJob.status == export_status.strip().upper())
    if search:
        filters.append(ExportJob.output_filename.ilike(f"%{search.strip()}%"))

    count_stmt = select(func.count(ExportJob.id)).where(*filters)
    total_result = await db.execute(count_stmt)
    total = total_result.scalar_one()

    sort_mapping = {
        "created_at": ExportJob.created_at,
        "output_filename": ExportJob.output_filename,
        "file_size_bytes": ExportJob.file_size_bytes,
        "render_time_seconds": ExportJob.render_time_seconds,
        "status": ExportJob.status,
    }
    sort_column = sort_mapping.get(sort_by, ExportJob.created_at)
    order_clause = sort_column.asc() if order.lower() == "asc" else sort_column.desc()

    stmt = (
        select(ExportJob, Clip.title)
        .outerjoin(Clip, ExportJob.clip_id == Clip.id)
        .where(*filters)
        .order_by(order_clause)
        .offset(offset)
        .limit(limit)
    )
    result = await db.execute(stmt)
    rows = result.all()

    items = [_serialize_export(e, clip_title=c_title) for e, c_title in rows]
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get(
    "/{export_id}",
    status_code=status.HTTP_200_OK,
    summary="Get Export Job Details",
    description="Retrieves render progress and output metadata for an export job."
)
async def get_export(
    export_id: str,
    clip_id: Optional[str] = Query(None, description="Optional Clip UUID ownership verification"),
    db: AsyncSession = Depends(get_database)
):
    """Retrieves single export job by ID."""
    stmt = (
        select(ExportJob, Clip.title)
        .outerjoin(Clip, ExportJob.clip_id == Clip.id)
        .where(ExportJob.id == export_id)
    )
    result = await db.execute(stmt)
    row = result.first()

    if not row or (clip_id and row[0].clip_id != clip_id):
        raise NotFoundError(f"Export job with id '{export_id}' was not found.")

    e, c_title = row
    return _serialize_export(e, clip_title=c_title)


@router.delete(
    "/{export_id}",
    status_code=status.HTTP_200_OK,
    summary="Delete Export Record",
    description="Deletes an export record from the database with optional disk file cleanup."
)
async def delete_export(
    export_id: str,
    delete_file: bool = Query(False, description="Also delete rendered video file from disk if present"),
    db: AsyncSession = Depends(get_database)
):
    """Deletes an export record, respecting the export retention lifecycle."""
    stmt = select(ExportJob).where(ExportJob.id == export_id)
    result = await db.execute(stmt)
    export_job = result.scalar_one_or_none()

    if not export_job:
        raise NotFoundError(f"Export record with id '{export_id}' was not found.")

    if export_job.status in ACTIVE_EXPORT_STATUSES:
        raise ConflictError(
            f"Export '{export_id}' is currently '{export_job.status}'. Cancel the render before deleting it."
        )

    file_unlinked = False
    if delete_file and export_job.output_path:
        resolved = resolve_export_disk_path(export_job.output_path)
        if resolved is not None and resolved.is_file():
            try:
                resolved.unlink()
                file_unlinked = True
            except OSError:
                pass

    await db.delete(export_job)
    await db.commit()
    return {"success": True, "id": export_id, "file_unlinked": file_unlinked}


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Trigger Export Rendering",
    description="Queues an FFmpeg libass subtitle burn-in MP4 export job with runtime NVENC/CPU detection."
)
async def trigger_export(
    payload: ExportRenderRequest,
    db: AsyncSession = Depends(get_database)
):
    """Initiates background subtitle burn-in MP4 export for the requested completed clip."""
    return await trigger_clip_burn_in_export(
        clip_id=payload.clip_id,
        force_cpu=payload.force_cpu,
        db=db,
    )


@router.post(
    "/{export_id}/cancel",
    status_code=status.HTTP_200_OK,
    summary="Cancel Export Render",
    description="Cancels a queued or active subtitle burn-in export job and cleans up scratch artifacts."
)
async def cancel_export(
    export_id: str,
    db: AsyncSession = Depends(get_database)
):
    """Cancels a queued or running export job cleanly."""
    export_job = await cancel_burn_in_by_export_id(export_id, db)
    clip = (await db.execute(select(Clip).where(Clip.id == export_job.clip_id))).scalar_one_or_none()
    return {
        "success": True,
        "id": export_job.id,
        "status": export_job.status,
        "export": _serialize_export(export_job, clip_title=clip.title if clip else None),
    }


@router.get(
    "/{export_id}/stream",
    status_code=status.HTTP_200_OK,
    summary="Stream Rendered Export MP4",
    description="Streams the validated burned-subtitle MP4 with HTTP 206 byte-range support."
)
async def stream_export(
    export_id: str,
    request: Request,
    clip_id: Optional[str] = Query(None, description="Optional Clip UUID ownership verification"),
    db: AsyncSession = Depends(get_database)
):
    """Streams rendered MP4 video only after validated COMPLETED status."""
    _, resolved_path = await _get_completed_export_file(export_id, db, clip_id=clip_id)
    return build_mp4_stream_response(request, resolved_path)


@router.get(
    "/{export_id}/download",
    status_code=status.HTTP_200_OK,
    summary="Download Rendered Export MP4",
    description="Downloads the validated burned-subtitle MP4 as a standalone file attachment."
)
async def download_export(
    export_id: str,
    clip_id: Optional[str] = Query(None, description="Optional Clip UUID ownership verification"),
    db: AsyncSession = Depends(get_database)
):
    """Serves completed rendered MP4 as an attachment download."""
    export_job, resolved_path = await _get_completed_export_file(export_id, db, clip_id=clip_id)
    raw_name = export_job.output_filename or f"{export_job.id}.mp4"
    safe_filename = Path(raw_name).name or f"{export_job.id}.mp4"
    return FileResponse(
        path=str(resolved_path),
        media_type="video/mp4",
        filename=safe_filename,
    )
