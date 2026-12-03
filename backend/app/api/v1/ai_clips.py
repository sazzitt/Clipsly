"""AI Auto Clips Batch REST API Endpoints.

Provides primary workflow endpoints to analyze a video, detect & review ranked
candidate clips, generate multiple clips with automatic subtitles, retry failures
without duplicating completed clips, regenerate individual items, and cancel cleanly.
"""
from datetime import datetime, timezone
import logging
from typing import Dict, List, Optional
import uuid

from fastapi import APIRouter, Body, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.dependencies import get_database
from backend.app.api.v1.clips import _serialize_clip
from backend.app.core.config import settings
from backend.app.core.exceptions import (
    ConflictError,
    InvalidFileFormatError,
    NotFoundError,
    ValidationError,
)
from backend.app.models.auto_clip_batch import AutoClipBatch, AutoClipBatchItem
from backend.app.models.clip import Clip
from backend.app.models.highlight import Highlight
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.video import Video
from backend.app.services.auto_clips import (
    AiAutoClipBatchActionRequest,
    AiAutoClipBatchResponse,
    AiAutoClipItemPatchRequest,
    AiAutoClipItemResponse,
    AiAutoClipRunRequest,
    cancel_auto_clip_batch,
    run_auto_clip_batch,
    run_generate_selected_items,
)
from backend.app.services.auto_clips.orchestrator import _recount_batch_stats, register_batch_job
from backend.app.services.auto_clips.schemas import VALID_DURATION_PRESETS
from backend.app.services.clip_generation import validate_conversion_mode
from backend.app.services.queue import job_queue
from backend.app.services.subtitles.presets import get_preset
from backend.app.services.subtitles.sync_service import resolve_default_subtitle_language
from backend.app.services.subtitles.transliteration import (
    SUBTITLE_LANGUAGE_HINGLISH,
    VALID_SUBTITLE_LANGUAGES,
    normalize_subtitle_language,
)

logger = logging.getLogger("clipsly.ai_clips_api")


def _validate_subtitle_language_value(lang: Optional[str]) -> Optional[str]:
    if lang is None:
        return None
    raw = lang.strip().lower()
    if not raw:
        return None
    normalized = normalize_subtitle_language(raw, default="__invalid__")
    if normalized == "__invalid__" or normalized not in VALID_SUBTITLE_LANGUAGES:
        raise ValidationError(
            f"Unsupported subtitle language '{lang}'. Allowed: {', '.join(VALID_SUBTITLE_LANGUAGES)}."
        )
    return normalized

router = APIRouter(prefix="/ai-clips", tags=["AI Auto Clips"])


def _validate_mode_and_preset(conversion_mode: Optional[str], subtitle_preset: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    normalized_mode: Optional[str] = None
    if conversion_mode is not None:
        try:
            normalized_mode = validate_conversion_mode(conversion_mode)
        except ValueError as exc:
            raise ValidationError(str(exc))

    normalized_preset: Optional[str] = None
    if subtitle_preset is not None:
        preset = get_preset(subtitle_preset)
        if not preset:
            raise ValidationError(
                f"Subtitle preset '{subtitle_preset}' is unsupported. Choose MINIMAL, MODERN, BOLD, KARAOKE_AMBER, PODCAST, or CINEMATIC."
            )
        normalized_preset = preset.id

    return normalized_mode, normalized_preset


async def _serialize_batch(batch: AutoClipBatch, db: AsyncSession) -> AiAutoClipBatchResponse:
    """Serializes an AutoClipBatch with joined Highlight and Clip details using explicit scalar queries."""
    video = await db.get(Video, batch.video_id)

    hl_ids = [i.highlight_id for i in batch.items if i.highlight_id]
    clip_ids = [i.clip_id for i in batch.items if i.clip_id]

    highlights_map: Dict[str, Highlight] = {}
    if hl_ids:
        res_hl = await db.execute(select(Highlight).where(Highlight.id.in_(hl_ids)))
        highlights_map = {h.id: h for h in res_hl.scalars().all()}

    clips_map: Dict[str, Clip] = {}
    if clip_ids:
        res_cl = await db.execute(select(Clip).where(Clip.id.in_(clip_ids)))
        clips_map = {c.id: c for c in res_cl.scalars().all()}

    serialized_items: List[AiAutoClipItemResponse] = []
    for item in sorted(batch.items, key=lambda x: x.rank):
        hl = highlights_map.get(item.highlight_id) if item.highlight_id else None
        cl = clips_map.get(item.clip_id) if item.clip_id else None
        serialized_items.append(
            AiAutoClipItemResponse(
                id=item.id,
                batch_id=item.batch_id,
                highlight_id=item.highlight_id,
                clip_id=item.clip_id,
                rank=item.rank,
                is_selected=item.is_selected,
                conversion_mode=item.conversion_mode,
                subtitle_preset=item.subtitle_preset,
                status=item.status,
                subtitle_status=item.subtitle_status,
                error_message=item.error_message,
                start_ms=hl.start_ms if hl else (cl.start_ms if cl else None),
                end_ms=hl.end_ms if hl else (cl.end_ms if cl else None),
                duration_ms=hl.duration_ms if hl else (cl.duration_ms if cl else None),
                composite_score=hl.composite_score if hl else None,
                hook_sentence=hl.hook_sentence if hl else None,
                transcript_excerpt=hl.transcript_excerpt if hl else None,
                explanation=hl.explanation if hl else None,
                category=hl.category if hl else None,
                clip=_serialize_clip(cl, video=video) if cl else None,
                completed_at=item.completed_at.isoformat() if item.completed_at else None,
                created_at=item.created_at.isoformat() if item.created_at else None,
                updated_at=item.updated_at.isoformat() if item.updated_at else None,
            )
        )

    return AiAutoClipBatchResponse(
        id=batch.id,
        video_id=batch.video_id,
        processing_job_id=batch.processing_job_id,
        status=batch.status,
        current_stage=batch.current_stage,
        progress_percent=batch.progress_percent,
        desired_clip_count=batch.desired_clip_count,
        clip_duration_preset=batch.clip_duration_preset,
        min_highlight_score=batch.min_highlight_score,
        conversion_mode=batch.conversion_mode,
        subtitle_enabled=batch.subtitle_enabled,
        subtitle_style_preset=batch.subtitle_style_preset,
        subtitle_language=getattr(batch, "subtitle_language", SUBTITLE_LANGUAGE_HINGLISH) or SUBTITLE_LANGUAGE_HINGLISH,
        auto_generate_clips=batch.auto_generate_clips,
        auto_publish=bool(getattr(batch, "auto_publish", False)),
        force_cpu=batch.force_cpu,
        transcription_model=batch.transcription_model,
        language=batch.language,
        total_candidates=batch.total_candidates,
        selected_count=batch.selected_count,
        completed_clips_count=batch.completed_clips_count,
        failed_clips_count=batch.failed_clips_count,
        error_message=batch.error_message,
        started_at=batch.started_at.isoformat() if batch.started_at else None,
        completed_at=batch.completed_at.isoformat() if batch.completed_at else None,
        created_at=batch.created_at.isoformat() if batch.created_at else None,
        updated_at=batch.updated_at.isoformat() if batch.updated_at else None,
        items=serialized_items,
    )


async def _load_batch_or_404(batch_id: str, db: AsyncSession) -> AutoClipBatch:
    stmt = (
        select(AutoClipBatch)
        .options(selectinload(AutoClipBatch.items))
        .where(AutoClipBatch.id == batch_id)
    )
    batch = (await db.execute(stmt)).scalar_one_or_none()
    if not batch:
        raise NotFoundError(f"AI Auto Clips batch '{batch_id}' was not found.")
    return batch


@router.post(
    "/videos/{video_id}/run",
    response_model=AiAutoClipBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Run AI Auto Clips Workflow",
    description="Starts end-to-end automated analysis, transcription, highlight detection, and optional multi-clip generation.",
)
async def start_ai_auto_clips(
    video_id: str,
    payload: Optional[AiAutoClipRunRequest] = Body(default=None),
    db: AsyncSession = Depends(get_database),
):
    req = payload or AiAutoClipRunRequest()

    preset_norm = (req.clip_duration_preset or "30-60").strip().lower()
    if preset_norm not in VALID_DURATION_PRESETS:
        raise ValidationError(
            f"Unsupported clip_duration_preset '{req.clip_duration_preset}'. Allowed: {sorted(VALID_DURATION_PRESETS)}."
        )
    req.clip_duration_preset = preset_norm

    if req.min_duration_seconds is not None and req.max_duration_seconds is not None:
        if req.min_duration_seconds > req.max_duration_seconds:
            raise ValidationError("min_duration_seconds cannot exceed max_duration_seconds.")

    mode, sub_preset = _validate_mode_and_preset(req.conversion_mode, req.subtitle_preset)
    req.conversion_mode = mode or "BLUR_PAD"
    req.subtitle_preset = sub_preset or "KARAOKE_AMBER"
    explicit_sub_lang = _validate_subtitle_language_value(req.subtitle_language)
    resolved_sub_lang = explicit_sub_lang or await resolve_default_subtitle_language(db)
    req.subtitle_language = resolved_sub_lang

    video = await db.get(Video, video_id)
    if not video:
        raise NotFoundError(f"Video with id '{video_id}' was not found.")

    if not video.audio_codec or video.audio_codec.lower() in ("none", "unknown", ""):
        raise InvalidFileFormatError("This video has no audio track and cannot be transcribed for AI Auto Clips.")

    if settings.ENFORCE_DURATION_LIMITS and video.duration_seconds > settings.MAX_VIDEO_DURATION_SECONDS:
        raise InvalidFileFormatError(
            f"Video duration ({video.duration_seconds:.1f}s) exceeds maximum supported "
            f"{int(settings.MAX_VIDEO_DURATION_SECONDS // 60)} minutes ({int(settings.MAX_VIDEO_DURATION_SECONDS)}s)."
        )

    if job_queue.is_video_active(video_id):
        raise ConflictError(
            f"A processing job is already queued or running for video '{video_id}'.",
            details={"video_id": video_id},
        )

    batch_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())

    job = ProcessingJob(
        id=job_id,
        video_id=video_id,
        job_type="AUTO_CLIP_BATCH",
        status="QUEUED",
        progress_percent=0.0,
        current_step="Queued AI Auto Clips workflow...",
    )
    db.add(job)
    await db.flush()

    from backend.app.services.publishing.config_service import get_publishing_config

    pub_cfg = await get_publishing_config(db)
    resolved_auto_publish = (
        bool(req.auto_publish) if req.auto_publish is not None else bool(pub_cfg.get("auto_publish_enabled", False))
    )
    req.auto_publish = resolved_auto_publish

    batch = AutoClipBatch(
        id=batch_id,
        video_id=video_id,
        processing_job_id=job_id,
        status="QUEUED",
        current_stage="Queued AI Auto Clips workflow...",
        progress_percent=0.0,
        desired_clip_count=req.desired_clip_count,
        clip_duration_preset=req.clip_duration_preset,
        min_highlight_score=req.min_highlight_score,
        conversion_mode=req.conversion_mode,
        subtitle_enabled=req.subtitle_enabled,
        subtitle_style_preset=req.subtitle_preset,
        subtitle_language=resolved_sub_lang,
        auto_generate_clips=req.auto_generate_clips,
        auto_publish=resolved_auto_publish,
        force_cpu=req.force_cpu,
        transcription_model=req.model_name,
        language=req.language,
    )
    db.add(batch)
    await db.commit()

    register_batch_job(job_id, batch_id)
    await job_queue.submit_job(
        job_id=job_id,
        video_id=video_id,
        handler=run_auto_clip_batch,
        job_kwargs={
            "batch_id": batch_id,
            "job_id": job_id,
            "request_dict": req.model_dump(),
        },
    )

    loaded = await _load_batch_or_404(batch_id, db)
    return await _serialize_batch(loaded, db)


@router.get(
    "/videos/{video_id}/batches",
    response_model=List[AiAutoClipBatchResponse],
    status_code=status.HTTP_200_OK,
    summary="List Video AI Auto Clips Batches",
)
async def list_video_batches(
    video_id: str,
    db: AsyncSession = Depends(get_database),
):
    video = await db.get(Video, video_id)
    if not video:
        raise NotFoundError(f"Video with id '{video_id}' was not found.")

    stmt = (
        select(AutoClipBatch)
        .options(selectinload(AutoClipBatch.items))
        .where(AutoClipBatch.video_id == video_id)
        .order_by(AutoClipBatch.created_at.desc())
    )
    batches = (await db.execute(stmt)).scalars().all()
    return [await _serialize_batch(b, db) for b in batches]


@router.get(
    "/batches/{batch_id}",
    response_model=AiAutoClipBatchResponse,
    status_code=status.HTTP_200_OK,
    summary="Get AI Auto Clips Batch Details",
)
async def get_batch_details(
    batch_id: str,
    db: AsyncSession = Depends(get_database),
):
    batch = await _load_batch_or_404(batch_id, db)
    return await _serialize_batch(batch, db)


@router.patch(
    "/batches/{batch_id}/items/{item_id}",
    response_model=AiAutoClipBatchResponse,
    status_code=status.HTTP_200_OK,
    summary="Update Candidate Selection or Framing Mode",
)
async def update_batch_item(
    batch_id: str,
    item_id: str,
    payload: AiAutoClipItemPatchRequest,
    db: AsyncSession = Depends(get_database),
):
    batch = await _load_batch_or_404(batch_id, db)
    if batch.status in ("ANALYZING", "TRANSCRIBING", "DETECTING", "GENERATING", "QUEUED"):
        raise ConflictError("Cannot modify candidate selections while batch processing is active.")

    item = next((i for i in batch.items if i.id == item_id), None)
    if not item:
        raise NotFoundError(f"Batch candidate item '{item_id}' not found in batch '{batch_id}'.")

    mode, sub_preset = _validate_mode_and_preset(payload.conversion_mode, payload.subtitle_preset)
    if payload.is_selected is not None:
        item.is_selected = payload.is_selected
        if item.status in ("PENDING", "SELECTED", "SKIPPED"):
            item.status = "SELECTED" if payload.is_selected else "PENDING"
    if mode is not None:
        item.conversion_mode = mode
    if sub_preset is not None:
        item.subtitle_preset = sub_preset

    await _recount_batch_stats(db, batch)
    await db.commit()
    loaded = await _load_batch_or_404(batch_id, db)
    return await _serialize_batch(loaded, db)


async def _enqueue_generation_action(
    batch: AutoClipBatch,
    db: AsyncSession,
    target_item_ids: Optional[List[str]] = None,
    regenerate_completed: bool = False,
    overrides: Optional[AiAutoClipBatchActionRequest] = None,
    stage_label: str = "Generating selected vertical clips...",
) -> AiAutoClipBatchResponse:
    if job_queue.is_video_active(batch.video_id):
        raise ConflictError(
            f"A processing job is already queued or running for video '{batch.video_id}'.",
            details={"video_id": batch.video_id, "batch_id": batch.id},
        )

    opts = overrides or AiAutoClipBatchActionRequest()
    mode, sub_preset = _validate_mode_and_preset(opts.conversion_mode, opts.subtitle_preset)
    if mode is not None:
        batch.conversion_mode = mode
        for item in batch.items:
            if item.status != "COMPLETED" or (target_item_ids and item.id in target_item_ids):
                item.conversion_mode = mode
    if sub_preset is not None:
        batch.subtitle_style_preset = sub_preset
        for item in batch.items:
            if item.status != "COMPLETED" or (target_item_ids and item.id in target_item_ids):
                item.subtitle_preset = sub_preset
    if opts.subtitle_enabled is not None:
        batch.subtitle_enabled = opts.subtitle_enabled
    if opts.subtitle_language is not None:
        validated_lang = _validate_subtitle_language_value(opts.subtitle_language)
        if validated_lang:
            batch.subtitle_language = validated_lang
    if opts.force_cpu is not None:
        batch.force_cpu = opts.force_cpu

    job_id = str(uuid.uuid4())
    job = ProcessingJob(
        id=job_id,
        video_id=batch.video_id,
        job_type="AUTO_CLIP_BATCH",
        status="QUEUED",
        progress_percent=batch.progress_percent or 55.0,
        current_step=stage_label[:64],
    )
    db.add(job)
    await db.flush()

    batch.processing_job_id = job_id
    batch.status = "GENERATING"
    batch.current_stage = stage_label
    batch.error_message = None
    batch.completed_at = None
    await _recount_batch_stats(db, batch)
    await db.commit()

    register_batch_job(job_id, batch.id)
    await job_queue.submit_job(
        job_id=job_id,
        video_id=batch.video_id,
        handler=run_generate_selected_items,
        job_kwargs={
            "batch_id": batch.id,
            "job_id": job_id,
            "target_item_ids": target_item_ids,
            "regenerate_completed": regenerate_completed,
            "force_cpu_override": opts.force_cpu,
        },
    )

    loaded = await _load_batch_or_404(batch.id, db)
    return await _serialize_batch(loaded, db)


@router.post(
    "/batches/{batch_id}/generate",
    response_model=AiAutoClipBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Generate All Selected Candidate Clips",
)
async def generate_selected_batch_clips(
    batch_id: str,
    payload: Optional[AiAutoClipBatchActionRequest] = Body(default=None),
    db: AsyncSession = Depends(get_database),
):
    batch = await _load_batch_or_404(batch_id, db)
    if batch.status in ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING", "GENERATING"):
        raise ConflictError("Batch is already queued or actively processing.")

    selected_pending = [
        i for i in batch.items if i.is_selected and i.status not in ("COMPLETED", "SKIPPED")
    ]
    if not selected_pending:
        raise ConflictError("No selected non-completed candidate clips remain in this batch.")

    return await _enqueue_generation_action(
        batch=batch,
        db=db,
        overrides=payload,
        stage_label=f"Generating {len(selected_pending)} selected clip(s)...",
    )


@router.post(
    "/batches/{batch_id}/retry",
    response_model=AiAutoClipBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry Failed/Incomplete Batch Clips Without Duplicating Completed Ones",
)
async def retry_batch_clips(
    batch_id: str,
    payload: Optional[AiAutoClipBatchActionRequest] = Body(default=None),
    db: AsyncSession = Depends(get_database),
):
    batch = await _load_batch_or_404(batch_id, db)
    if batch.status in ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING", "GENERATING"):
        raise ConflictError("Batch is already queued or actively processing.")

    retryable = [
        i for i in batch.items if i.is_selected and i.status in ("FAILED", "CANCELLED", "PENDING", "SELECTED")
    ]
    if not retryable:
        raise ConflictError("No failed, cancelled, or pending selected candidates to retry.")

    return await _enqueue_generation_action(
        batch=batch,
        db=db,
        overrides=payload,
        stage_label=f"Retrying {len(retryable)} incomplete clip(s)...",
    )


@router.post(
    "/batches/{batch_id}/items/{item_id}/regenerate",
    response_model=AiAutoClipBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Regenerate Individual Batch Clip",
)
async def regenerate_single_batch_item(
    batch_id: str,
    item_id: str,
    payload: Optional[AiAutoClipBatchActionRequest] = Body(default=None),
    db: AsyncSession = Depends(get_database),
):
    batch = await _load_batch_or_404(batch_id, db)
    if batch.status in ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING", "GENERATING"):
        raise ConflictError("Batch is already queued or actively processing.")

    item = next((i for i in batch.items if i.id == item_id), None)
    if not item:
        raise NotFoundError(f"Batch candidate item '{item_id}' was not found.")
    item.is_selected = True

    return await _enqueue_generation_action(
        batch=batch,
        db=db,
        target_item_ids=[item_id],
        regenerate_completed=True,
        overrides=payload,
        stage_label=f"Regenerating candidate #{item.rank}...",
    )


@router.post(
    "/batches/{batch_id}/cancel",
    response_model=AiAutoClipBatchResponse,
    status_code=status.HTTP_200_OK,
    summary="Cancel Active AI Auto Clips Batch",
)
async def cancel_batch(
    batch_id: str,
    db: AsyncSession = Depends(get_database),
):
    batch = await cancel_auto_clip_batch(batch_id, db=db)
    loaded = await _load_batch_or_404(batch.id, db)
    return await _serialize_batch(loaded, db)
