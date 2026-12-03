"""AI Auto Clips End-to-End Batch Orchestrator.

Coordinates:
Video Validation -> Audio Extraction -> Long-Video Transcription ->
Highlight Detection -> Sequential Multi-Clip Generation -> Subtitle Sync
using Clipsly's existing sequential JobQueueManager and per-stage services.
"""
import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.core.exceptions import ConflictError, InvalidFileFormatError, NotFoundError
from backend.app.models.audio_asset import AudioAsset
from backend.app.models.auto_clip_batch import AutoClipBatch, AutoClipBatchItem
from backend.app.models.clip import Clip
from backend.app.models.highlight import Highlight
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.transcript import Transcript
from backend.app.models.video import Video
from backend.app.services.audio_extraction import (
    cancel_audio_extraction,
    extract_and_preprocess_audio,
    inspect_audio_streams,
)
from backend.app.services.auto_clips.schemas import (
    AiAutoClipRunRequest,
    resolve_detection_config,
)
from backend.app.services.clip_generation.generator import (
    cancel_clip_generation,
    execute_clip_generation,
)
from backend.app.services.clip_generation.schemas import (
    ClipGenerationRequest,
    normalize_conversion_mode,
)
from backend.app.services.highlight_detection.detector import (
    cancel_highlight_detection,
    detect_highlights_pipeline,
)
from backend.app.services.subtitles.burn_service import redact_host_paths
from backend.app.services.subtitles.presets import DEFAULT_PRESET_ID
from backend.app.services.subtitles.schemas import SubtitleGenerateRequest
from backend.app.services.subtitles.sync_service import create_subtitle_track_for_clip
from backend.app.services.transcription import (
    cancel_transcription,
    transcribe_audio_pipeline,
)

logger = logging.getLogger("clipsly.auto_clips.orchestrator")

# In-memory cooperative cancellation & active-child tracking
_cancelled_batches: Set[str] = set()
_batch_active_child: Dict[str, Tuple[str, str]] = {}   # batch_id -> (child_job_type, child_job_id)
_job_to_batch: Dict[str, str] = {}                     # processing_job_id -> batch_id
_ACTIVE_BATCH_STATUSES = ("QUEUED", "ANALYZING", "TRANSCRIBING", "DETECTING", "GENERATING")


def register_batch_job(processing_job_id: str, batch_id: str) -> None:
    _job_to_batch[processing_job_id] = batch_id


def unregister_batch_job(processing_job_id: Optional[str]) -> None:
    if processing_job_id:
        _job_to_batch.pop(processing_job_id, None)


def _is_batch_cancelled(batch_id: str, processing_job_id: Optional[str] = None) -> bool:
    if batch_id in _cancelled_batches:
        return True
    if processing_job_id:
        from backend.app.services.queue import job_queue
        if processing_job_id in job_queue._cancelled_job_ids:
            return True
    return False


async def _update_batch_progress(
    batch_id: str,
    job_id: Optional[str],
    status: str,
    stage: str,
    progress_percent: float,
) -> None:
    """Persists batch and parent ProcessingJob telemetry cleanly."""
    clamped = round(min(100.0, max(0.0, float(progress_percent))), 1)
    async with AsyncSessionLocal() as session:
        batch = await session.get(AutoClipBatch, batch_id)
        if batch and batch.status != "CANCELLED":
            batch.status = status
            batch.current_stage = stage
            batch.progress_percent = clamped
        if job_id:
            job = await session.get(ProcessingJob, job_id)
            if job and job.status != "CANCELLED":
                if job.status in ("PENDING", "QUEUED"):
                    job.status = "PROCESSING"
                    job.started_at = job.started_at or datetime.now(timezone.utc)
                job.progress_percent = clamped
                job.current_step = stage[:64]
        await session.commit()


async def _cancel_active_child(batch_id: str, db: Optional[AsyncSession] = None) -> None:
    """Cancels whichever child processing step/FFmpeg process is currently running for batch_id."""
    child = _batch_active_child.get(batch_id)
    if not child:
        return
    child_type, child_job_id = child
    try:
        if child_type == "AUDIO_EXTRACTION":
            await cancel_audio_extraction(child_job_id, db)
        elif child_type == "TRANSCRIPTION":
            await cancel_transcription(child_job_id, db)
        elif child_type == "HIGHLIGHT_DETECTION":
            await cancel_highlight_detection(child_job_id, db)
        elif child_type == "CLIP_GENERATION":
            await cancel_clip_generation(child_job_id, db)
    except ConflictError:
        pass
    except Exception as exc:
        logger.debug("Ignoring child cancellation error for batch %s (%s): %s", batch_id, child_job_id, exc)


async def cancel_auto_clip_batch(batch_id: str, db: Optional[AsyncSession] = None) -> AutoClipBatch:
    """Cooperatively cancels an active or queued AI Auto Clips batch and its pending items."""
    _cancelled_batches.add(batch_id)
    await _cancel_active_child(batch_id, db)

    async def _apply_cancel(session: AsyncSession) -> AutoClipBatch:
        stmt = (
            select(AutoClipBatch)
            .options(selectinload(AutoClipBatch.items))
            .where(AutoClipBatch.id == batch_id)
        )
        batch = (await session.execute(stmt)).scalar_one_or_none()
        if not batch:
            raise NotFoundError(f"AI Auto Clips batch '{batch_id}' was not found.")
        if batch.status in ("COMPLETED", "PARTIAL_COMPLETED", "FAILED", "CANCELLED"):
            raise ConflictError(f"Batch '{batch_id}' is already in terminal state '{batch.status}'.")

        now = datetime.now(timezone.utc)
        batch.status = "CANCELLED"
        batch.current_stage = "Cancelled by user"
        batch.error_message = "AI Auto Clips batch was cancelled by user."
        batch.completed_at = now

        if batch.processing_job_id:
            from backend.app.services.queue import job_queue
            job_queue._cancelled_job_ids.add(batch.processing_job_id)
            job_queue._queued_video_ids.discard(batch.video_id)
            pjob = await session.get(ProcessingJob, batch.processing_job_id)
            if pjob and pjob.status not in ("COMPLETED", "FAILED", "CANCELLED"):
                pjob.status = "CANCELLED"
                pjob.current_step = "Cancelled by user"
                pjob.error_message = "AI Auto Clips batch was cancelled by user."
                pjob.completed_at = now

        for item in batch.items:
            if item.status in ("PENDING", "SELECTED", "GENERATING", "SUBTITLING"):
                item.status = "CANCELLED"
                item.error_message = "Batch cancelled by user."

        await _recount_batch_stats(session, batch)
        await session.commit()
        await session.refresh(batch)
        return batch

    if db is not None:
        return await _apply_cancel(db)
    async with AsyncSessionLocal() as session:
        return await _apply_cancel(session)


async def cancel_auto_clip_batch_by_job_id(job_id: str, db: Optional[AsyncSession] = None) -> bool:
    """Cancels an AI Auto Clips batch referenced by its ProcessingJob ID."""
    batch_id = _job_to_batch.get(job_id)
    if not batch_id:
        async def _lookup(session: AsyncSession) -> Optional[str]:
            res = await session.execute(
                select(AutoClipBatch.id).where(AutoClipBatch.processing_job_id == job_id)
            )
            return res.scalar_one_or_none()
        if db is not None:
            batch_id = await _lookup(db)
        else:
            async with AsyncSessionLocal() as s:
                batch_id = await _lookup(s)

    if not batch_id:
        return False

    try:
        await cancel_auto_clip_batch(batch_id, db)
    except ConflictError:
        return False
    return True


async def _recount_batch_stats(session: AsyncSession, batch: AutoClipBatch) -> None:
    res = await session.execute(
        select(AutoClipBatchItem).where(AutoClipBatchItem.batch_id == batch.id)
    )
    items = res.scalars().all()
    batch.total_candidates = len(items)
    batch.selected_count = sum(1 for i in items if i.is_selected)
    batch.completed_clips_count = sum(1 for i in items if i.status == "COMPLETED")
    batch.failed_clips_count = sum(1 for i in items if i.status == "FAILED")


def _clean_clip_title(highlight: Highlight) -> str:
    raw = (highlight.hook_sentence or highlight.summary or f"AI Highlight #{highlight.rank or 1}").strip()
    if len(raw) > 56:
        raw = raw[:53].rstrip() + "..."
    return raw or "AI Auto Clip"


async def _create_child_job(video_id: str, job_type: str, step: str) -> str:
    child_id = str(uuid.uuid4())
    async with AsyncSessionLocal() as session:
        job = ProcessingJob(
            id=child_id,
            video_id=video_id,
            job_type=job_type,
            status="QUEUED",
            progress_percent=0.0,
            current_step=step[:64],
            started_at=datetime.now(timezone.utc),
        )
        session.add(job)
        await session.commit()
    return child_id


async def _has_completed_audio(video_id: str) -> bool:
    async with AsyncSessionLocal() as session:
        res = await session.execute(
            select(AudioAsset).where(AudioAsset.video_id == video_id, AudioAsset.status == "COMPLETED")
        )
        asset = res.scalar_one_or_none()
        if not asset or not asset.file_path:
            return False
        p = Path(asset.file_path)
        if not p.is_absolute():
            p = settings.STORAGE_DIR.parent / asset.file_path
        return p.exists() and p.is_file() and p.stat().st_size > 0


async def _has_active_transcript(video_id: str) -> bool:
    async with AsyncSessionLocal() as session:
        res = await session.execute(
            select(Transcript.id).where(
                Transcript.video_id == video_id,
                Transcript.is_active == True,
                Transcript.status == "COMPLETED",
            )
        )
        return res.scalar_one_or_none() is not None


async def _mark_batch_cancelled(batch_id: str, job_id: Optional[str]) -> None:
    async with AsyncSessionLocal() as session:
        stmt = (
            select(AutoClipBatch)
            .options(selectinload(AutoClipBatch.items))
            .where(AutoClipBatch.id == batch_id)
        )
        batch = (await session.execute(stmt)).scalar_one_or_none()
        now = datetime.now(timezone.utc)
        if batch:
            batch.status = "CANCELLED"
            batch.current_stage = "Cancelled by user"
            batch.error_message = "AI Auto Clips batch was cancelled by user."
            batch.completed_at = batch.completed_at or now
            for item in batch.items:
                if item.status in ("PENDING", "SELECTED", "GENERATING", "SUBTITLING"):
                    item.status = "CANCELLED"
                    item.error_message = "Batch cancelled by user."
            await _recount_batch_stats(session, batch)
        if job_id:
            pjob = await session.get(ProcessingJob, job_id)
            if pjob and pjob.status not in ("COMPLETED", "FAILED", "CANCELLED"):
                pjob.status = "CANCELLED"
                pjob.current_step = "Cancelled by user"
                pjob.error_message = "AI Auto Clips batch was cancelled by user."
                pjob.completed_at = pjob.completed_at or now
        await session.commit()


async def _execute_batch_items(
    batch_id: str,
    job_id: Optional[str],
    target_item_ids: Optional[List[str]] = None,
    regenerate_completed: bool = False,
    force_cpu_override: Optional[bool] = None,
    progress_start: float = 55.0,
) -> None:
    """Sequentially generates vertical MP4 clips + clip-relative subtitles with per-item failure isolation."""
    async with AsyncSessionLocal() as session:
        stmt = (
            select(AutoClipBatch)
            .options(selectinload(AutoClipBatch.items))
            .where(AutoClipBatch.id == batch_id)
        )
        batch = (await session.execute(stmt)).scalar_one_or_none()
        if not batch:
            return
        video = await session.get(Video, batch.video_id)
        if not video:
            raise NotFoundError(f"Source video '{batch.video_id}' was not found.")

        use_force_cpu = batch.force_cpu if force_cpu_override is None else force_cpu_override
        subtitle_enabled = batch.subtitle_enabled
        subtitle_language = getattr(batch, "subtitle_language", None) or "hinglish"

        if target_item_ids is not None:
            id_set = set(target_item_ids)
            todo_ids = [
                item.id
                for item in batch.items
                if item.id in id_set and (regenerate_completed or item.status != "COMPLETED")
            ]
        else:
            todo_ids = [
                item.id
                for item in batch.items
                if item.is_selected and item.status not in ("COMPLETED", "SKIPPED")
            ]

    total_todo = len(todo_ids)
    if total_todo == 0:
        await _finalize_batch_state(batch_id, job_id)
        return

    for idx, item_id in enumerate(todo_ids):
        if _is_batch_cancelled(batch_id, job_id):
            await _mark_batch_cancelled(batch_id, job_id)
            return

        base_pct = progress_start + (idx / max(1, total_todo)) * (98.0 - progress_start)
        stage_msg = f"Generating clip {idx + 1}/{total_todo}"
        await _update_batch_progress(batch_id, job_id, "GENERATING", stage_msg, base_pct)

        clip_id_created: Optional[str] = None
        clip_job_id: Optional[str] = None

        try:
            async with AsyncSessionLocal() as session:
                batch_obj = await session.get(AutoClipBatch, batch_id)
                item = await session.get(AutoClipBatchItem, item_id)
                if not batch_obj or not item:
                    continue
                highlight = await session.get(Highlight, item.highlight_id) if item.highlight_id else None
                video_obj = await session.get(Video, batch_obj.video_id)
                if not highlight or not video_obj:
                    raise InvalidFileFormatError("Highlight or parent video record no longer exists.")

                if highlight.end_ms <= highlight.start_ms or (highlight.end_ms - highlight.start_ms) < 5000:
                    raise InvalidFileFormatError("Highlight timing does not meet minimum 5.0s clip duration.")

                max_end_ms = (
                    int(round(video_obj.duration_seconds * 1000))
                    if (video_obj.duration_seconds and video_obj.duration_seconds > 0)
                    else None
                )
                clipped_end = min(highlight.end_ms, max_end_ms) if max_end_ms is not None else highlight.end_ms
                if clipped_end <= highlight.start_ms or (clipped_end - highlight.start_ms) < 5000:
                    raise InvalidFileFormatError("Highlight bounds exceed valid source video duration.")

                mode = normalize_conversion_mode(item.conversion_mode or batch_obj.conversion_mode)
                preset_id = (item.subtitle_preset or batch_obj.subtitle_style_preset or DEFAULT_PRESET_ID).upper()
                title = _clean_clip_title(highlight)
                duration_ms = clipped_end - highlight.start_ms

                clip: Optional[Clip] = None
                if item.clip_id:
                    clip = await session.get(Clip, item.clip_id)

                if clip is None:
                    clip = Clip(
                        video_id=video_obj.id,
                        highlight_id=highlight.id,
                        title=title,
                        start_ms=highlight.start_ms,
                        end_ms=clipped_end,
                        duration_ms=duration_ms,
                        aspect_ratio_mode=mode,
                        conversion_mode=mode,
                        subtitle_enabled=subtitle_enabled,
                        subtitle_style_preset=preset_id,
                        status="QUEUED",
                    )
                    session.add(clip)
                    await session.flush()
                    item.clip_id = clip.id
                else:
                    clip.title = title
                    clip.start_ms = highlight.start_ms
                    clip.end_ms = clipped_end
                    clip.duration_ms = duration_ms
                    clip.aspect_ratio_mode = mode
                    clip.conversion_mode = mode
                    clip.subtitle_enabled = subtitle_enabled
                    clip.subtitle_style_preset = preset_id
                    clip.status = "QUEUED"
                    clip.error_message = None

                clip_job = ProcessingJob(
                    id=str(uuid.uuid4()),
                    video_id=video_obj.id,
                    job_type="CLIP_GENERATION",
                    status="QUEUED",
                    progress_percent=0.0,
                    current_step=f"Queued auto clip {idx + 1}/{total_todo}",
                )
                session.add(clip_job)
                item.status = "GENERATING"
                item.error_message = None
                item.subtitle_status = "PENDING"
                await session.commit()
                clip_id_created = clip.id
                clip_job_id = clip_job.id

                req_dict = ClipGenerationRequest(
                    video_id=video_obj.id,
                    highlight_id=highlight.id,
                    title=clip.title,
                    start_ms=clip.start_ms,
                    end_ms=clip.end_ms,
                    aspect_ratio_mode=mode,
                    conversion_mode=mode,
                ).model_dump()

            _batch_active_child[batch_id] = ("CLIP_GENERATION", clip_job_id)
            try:
                await execute_clip_generation(
                    job_id=clip_job_id,
                    clip_id=clip_id_created,
                    req_dict=req_dict,
                    force_cpu=use_force_cpu,
                )
            finally:
                _batch_active_child.pop(batch_id, None)

            if _is_batch_cancelled(batch_id, job_id):
                await _mark_batch_cancelled(batch_id, job_id)
                return

            async with AsyncSessionLocal() as session:
                refreshed_clip = await session.get(Clip, clip_id_created)
                refreshed_item = await session.get(AutoClipBatchItem, item_id)
                if not refreshed_clip or not refreshed_item:
                    continue

                if refreshed_clip.status == "CANCELLED":
                    refreshed_item.status = "CANCELLED"
                    refreshed_item.error_message = "Clip generation cancelled by user."
                    await session.commit()
                    await _mark_batch_cancelled(batch_id, job_id)
                    return

                if refreshed_clip.status != "COMPLETED":
                    raise RuntimeError(refreshed_clip.error_message or "FFmpeg clip rendering failed.")

                if subtitle_enabled:
                    refreshed_item.status = "SUBTITLING"
                    await session.commit()
                    await _update_batch_progress(
                        batch_id,
                        job_id,
                        "GENERATING",
                        f"Generating subtitles for clip {idx + 1}/{total_todo}",
                        min(99.0, base_pct + ((98.0 - progress_start) / max(1, total_todo)) * 0.7),
                    )
                    preset_id = (refreshed_item.subtitle_preset or DEFAULT_PRESET_ID).upper()
                    eff_sub_lang = getattr(batch_obj, "subtitle_language", None) or subtitle_language or "hinglish"
                    try:
                        track = await create_subtitle_track_for_clip(
                            session=session,
                            clip_id=refreshed_clip.id,
                            request=SubtitleGenerateRequest(preset_name=preset_id, language=eff_sub_lang),
                        )
                        refreshed_clip.subtitle_enabled = True
                        refreshed_clip.subtitle_style_preset = preset_id
                        refreshed_item.subtitle_status = (
                            "GENERATED" if track and track.compile_status == "COMPILED" else "FAILED"
                        )
                    except Exception as sub_exc:
                        logger.warning(
                            "Subtitle generation failed for auto-clip %s: %s",
                            refreshed_clip.id,
                            sub_exc,
                        )
                        refreshed_item.subtitle_status = "FAILED"
                else:
                    refreshed_item.subtitle_status = "SKIPPED"

                refreshed_item.status = "COMPLETED"
                refreshed_item.error_message = None
                refreshed_item.completed_at = datetime.now(timezone.utc)
                batch_row = await session.get(AutoClipBatch, batch_id)
                if batch_row:
                    await _recount_batch_stats(session, batch_row)
                await session.commit()

                # Stage 5 (Optional v1.2 Auto Publish): render burned MP4 + prepare metadata + respect rights gate
                should_auto_pub = bool(getattr(batch_obj, "auto_publish", False))
                if not should_auto_pub:
                    from backend.app.services.publishing.config_service import get_publishing_config

                    pub_cfg = await get_publishing_config(session)
                    should_auto_pub = bool(pub_cfg.get("auto_publish_enabled", False))

                if should_auto_pub and (not subtitle_enabled or refreshed_item.subtitle_status == "GENERATED"):
                    try:
                        from backend.app.services.publishing.publish_orchestrator import (
                            execute_publish_job,
                            prepare_publish_job,
                        )

                        pub_job = await prepare_publish_job(
                            session,
                            clip_id=refreshed_clip.id,
                            batch_id=batch_id,
                            schedule_mode="IMMEDIATE",
                            auto_triggered=True,
                            idempotency_key=f"batch:{batch_id}:clip:{refreshed_clip.id}",
                            ensure_export=subtitle_enabled,
                            force_cpu=use_force_cpu,
                        )
                        if pub_job.overall_status == "READY":
                            asyncio.create_task(execute_publish_job(pub_job.id))
                    except Exception as pub_exc:
                        logger.warning(
                            "Auto-publish preparation skipped/failed for clip %s: %s",
                            refreshed_clip.id,
                            pub_exc,
                        )

        except asyncio.CancelledError:
            await _mark_batch_cancelled(batch_id, job_id)
            return
        except Exception as item_exc:
            redacted_err = redact_host_paths(str(item_exc)) or "Clip generation failed."
            logger.warning("Isolated failure on batch %s item %s: %s", batch_id, item_id, redacted_err)
            async with AsyncSessionLocal() as session:
                item_row = await session.get(AutoClipBatchItem, item_id)
                if item_row:
                    item_row.status = "FAILED"
                    item_row.subtitle_status = "SKIPPED"
                    item_row.error_message = redacted_err
                if clip_id_created:
                    clip_row = await session.get(Clip, clip_id_created)
                    if clip_row and clip_row.status != "COMPLETED":
                        clip_row.status = "FAILED"
                        clip_row.error_message = redacted_err
                batch_row = await session.get(AutoClipBatch, batch_id)
                if batch_row:
                    await _recount_batch_stats(session, batch_row)
                await session.commit()

    await _finalize_batch_state(batch_id, job_id)


async def _finalize_batch_state(batch_id: str, job_id: Optional[str]) -> None:
    """Computes final deterministic batch & parent job status from item outcomes."""
    async with AsyncSessionLocal() as session:
        stmt = (
            select(AutoClipBatch)
            .options(selectinload(AutoClipBatch.items))
            .where(AutoClipBatch.id == batch_id)
        )
        batch = (await session.execute(stmt)).scalar_one_or_none()
        if not batch:
            return
        if batch.status == "CANCELLED":
            return

        await _recount_batch_stats(session, batch)
        now = datetime.now(timezone.utc)
        completed = batch.completed_clips_count
        failed = batch.failed_clips_count

        if failed == 0 and completed > 0:
            batch.status = "COMPLETED"
            batch.current_stage = f"Generated {completed} vertical clip(s) cleanly"
            batch.error_message = None
            job_status = "COMPLETED"
        elif completed > 0 and failed > 0:
            batch.status = "PARTIAL_COMPLETED"
            batch.current_stage = f"Completed with isolation: {completed} succeeded, {failed} failed"
            batch.error_message = f"{failed} clip(s) failed while {completed} succeeded."
            job_status = "COMPLETED"
        elif failed > 0 and completed == 0:
            batch.status = "FAILED"
            batch.current_stage = "All selected clips failed to render"
            batch.error_message = "All selected clip generation items failed."
            job_status = "FAILED"
        elif batch.total_candidates > 0:
            batch.status = "CANDIDATES_READY"
            batch.current_stage = f"{batch.total_candidates} candidate clips ready for selection"
            batch.progress_percent = 55.0
            job_status = "COMPLETED"
            if job_id:
                pjob = await session.get(ProcessingJob, job_id)
                if pjob:
                    pjob.status = "COMPLETED"
                    pjob.progress_percent = 100.0
                    pjob.current_step = batch.current_stage[:64]
                    pjob.completed_at = now
            await session.commit()
            return
        else:
            batch.status = "COMPLETED"
            batch.current_stage = "Completed (0 candidates met criteria)"
            batch.error_message = "No highlight candidates matched the score and duration filters."
            job_status = "COMPLETED"

        batch.progress_percent = 100.0
        batch.completed_at = now
        if job_id:
            pjob = await session.get(ProcessingJob, job_id)
            if pjob and pjob.status != "CANCELLED":
                pjob.status = job_status
                pjob.progress_percent = 100.0
                pjob.current_step = batch.current_stage[:64]
                if job_status == "FAILED":
                    pjob.error_message = batch.error_message
                pjob.completed_at = now
        await session.commit()


async def run_auto_clip_batch(
    batch_id: str,
    job_id: str,
    request_dict: Dict[str, Any],
) -> None:
    """Sequential end-to-end AI Auto Clips job handler submitted to JobQueueManager."""
    req = AiAutoClipRunRequest(**request_dict)
    register_batch_job(job_id, batch_id)

    try:
        async with AsyncSessionLocal() as session:
            batch = await session.get(AutoClipBatch, batch_id)
            if not batch:
                return
            video_id = batch.video_id
            video = await session.get(Video, video_id)
            if not video:
                raise NotFoundError(f"Source video '{video_id}' was not found.")
            if not video.audio_codec or video.audio_codec.lower() in ("none", "unknown", ""):
                raise InvalidFileFormatError("Source video has no audio track for AI analysis.")
            if settings.ENFORCE_DURATION_LIMITS and video.duration_seconds > settings.MAX_VIDEO_DURATION_SECONDS:
                raise InvalidFileFormatError(
                    f"Video duration ({video.duration_seconds:.1f}s) exceeds maximum supported "
                    f"{int(settings.MAX_VIDEO_DURATION_SECONDS // 60)} minutes ({int(settings.MAX_VIDEO_DURATION_SECONDS)}s)."
                )
            batch.started_at = datetime.now(timezone.utc)
            await session.commit()

        # Stage 1: Analyze & Extract Audio if not already completed
        if _is_batch_cancelled(batch_id, job_id):
            await _mark_batch_cancelled(batch_id, job_id)
            return

        await _update_batch_progress(batch_id, job_id, "ANALYZING", "Analyzing video & extracting audio...", 10.0)
        if not await _has_completed_audio(video_id):
            audio_job_id = await _create_child_job(video_id, "AUDIO_EXTRACTION", "Extracting 16kHz PCM audio")
            _batch_active_child[batch_id] = ("AUDIO_EXTRACTION", audio_job_id)
            try:
                await extract_and_preprocess_audio(video_id=video_id, job_id=audio_job_id)
            finally:
                _batch_active_child.pop(batch_id, None)

        if _is_batch_cancelled(batch_id, job_id):
            await _mark_batch_cancelled(batch_id, job_id)
            return

        # Stage 2: Transcribe full video if missing (supports long-video chunking)
        await _update_batch_progress(batch_id, job_id, "TRANSCRIBING", "Transcribing full video speech...", 25.0)
        if req.force_retranscribe or not await _has_active_transcript(video_id):
            tx_job_id = await _create_child_job(video_id, "TRANSCRIPTION", "Running Faster-Whisper transcription")
            _batch_active_child[batch_id] = ("TRANSCRIPTION", tx_job_id)
            try:
                tx_lang_hint = req.language or (
                    "hinglish" if (req.subtitle_language or "hinglish") == "english" else req.subtitle_language
                )
                await transcribe_audio_pipeline(
                    video_id=video_id,
                    job_id=tx_job_id,
                    model_name=req.model_name,
                    language=tx_lang_hint,
                    force_retranscribe=req.force_retranscribe,
                )
            finally:
                _batch_active_child.pop(batch_id, None)

        if _is_batch_cancelled(batch_id, job_id):
            await _mark_batch_cancelled(batch_id, job_id)
            return

        # Stage 3: Detect & Rank Highlight Candidates via existing 4D Engine
        await _update_batch_progress(batch_id, job_id, "DETECTING", "Detecting interesting moments...", 48.0)
        hl_config = resolve_detection_config(
            desired_clip_count=req.desired_clip_count,
            clip_duration_preset=req.clip_duration_preset,
            min_highlight_score=req.min_highlight_score,
            min_duration_seconds=req.min_duration_seconds,
            max_duration_seconds=req.max_duration_seconds,
            force_redetect=req.force_redetect,
        )
        hl_job_id = await _create_child_job(video_id, "HIGHLIGHT_DETECTION", "Scoring highlight candidates")
        _batch_active_child[batch_id] = ("HIGHLIGHT_DETECTION", hl_job_id)
        try:
            detected = await detect_highlights_pipeline(
                video_id=video_id,
                job_id=hl_job_id,
                config=hl_config,
            )
        finally:
            _batch_active_child.pop(batch_id, None)

        if _is_batch_cancelled(batch_id, job_id):
            await _mark_batch_cancelled(batch_id, job_id)
            return

        # Persist ranked AutoClipBatchItem rows
        mode = normalize_conversion_mode(req.conversion_mode)
        preset_id = (req.subtitle_preset or DEFAULT_PRESET_ID).upper()
        async with AsyncSessionLocal() as session:
            batch_row = await session.get(AutoClipBatch, batch_id)
            if not batch_row:
                return

            ordered = sorted(
                detected,
                key=lambda h: (h.rank if h.rank is not None else 9999, -h.composite_score, h.start_ms),
            )
            for idx, hl in enumerate(ordered, 1):
                selected = idx <= req.desired_clip_count
                session.add(
                    AutoClipBatchItem(
                        id=str(uuid.uuid4()),
                        batch_id=batch_id,
                        highlight_id=hl.id,
                        rank=hl.rank or idx,
                        is_selected=selected,
                        conversion_mode=mode,
                        subtitle_preset=preset_id,
                        status="SELECTED" if selected else "PENDING",
                        subtitle_status="PENDING" if req.subtitle_enabled else "SKIPPED",
                    )
                )
            await session.flush()
            await _recount_batch_stats(session, batch_row)

            if not ordered:
                batch_row.status = "COMPLETED"
                batch_row.current_stage = "Completed (0 highlight candidates matched filters)"
                batch_row.progress_percent = 100.0
                batch_row.error_message = "No speech segments matched the requested highlight score and duration window."
                batch_row.completed_at = datetime.now(timezone.utc)
                pjob = await session.get(ProcessingJob, job_id)
                if pjob:
                    pjob.status = "COMPLETED"
                    pjob.progress_percent = 100.0
                    pjob.current_step = batch_row.current_stage[:64]
                    pjob.completed_at = batch_row.completed_at
                await session.commit()
                return

            if not req.auto_generate_clips:
                batch_row.status = "CANDIDATES_READY"
                batch_row.current_stage = f"{len(ordered)} candidate clips ready for selection"
                batch_row.progress_percent = 55.0
                pjob = await session.get(ProcessingJob, job_id)
                if pjob:
                    pjob.status = "COMPLETED"
                    pjob.progress_percent = 100.0
                    pjob.current_step = batch_row.current_stage[:64]
                    pjob.completed_at = datetime.now(timezone.utc)
                await session.commit()
                return

            await session.commit()

        # Stage 4: Sequentially Generate Selected Clips + Subtitles
        await _execute_batch_items(
            batch_id=batch_id,
            job_id=job_id,
            force_cpu_override=req.force_cpu,
            progress_start=55.0,
        )

    except asyncio.CancelledError:
        await _mark_batch_cancelled(batch_id, job_id)
    except Exception as exc:
        err = redact_host_paths(str(exc)) or "AI Auto Clips pipeline failed."
        logger.error("AI Auto Clips batch %s failed: %s", batch_id, err)
        async with AsyncSessionLocal() as session:
            batch_row = await session.get(AutoClipBatch, batch_id)
            now = datetime.now(timezone.utc)
            if batch_row and batch_row.status != "CANCELLED":
                batch_row.status = "FAILED"
                batch_row.current_stage = "Analysis failed"
                batch_row.error_message = err
                batch_row.completed_at = now
            pjob = await session.get(ProcessingJob, job_id)
            if pjob and pjob.status != "CANCELLED":
                pjob.status = "FAILED"
                pjob.current_step = "AI Auto Clips failed"
                pjob.error_message = err
                pjob.completed_at = now
            await session.commit()
    finally:
        unregister_batch_job(job_id)
        _batch_active_child.pop(batch_id, None)
        _cancelled_batches.discard(batch_id)


async def run_generate_selected_items(
    batch_id: str,
    job_id: str,
    target_item_ids: Optional[List[str]] = None,
    regenerate_completed: bool = False,
    force_cpu_override: Optional[bool] = None,
) -> None:
    """Sequential worker handler for generating/retrying/regenerating selected candidate items."""
    register_batch_job(job_id, batch_id)
    try:
        if _is_batch_cancelled(batch_id, job_id):
            await _mark_batch_cancelled(batch_id, job_id)
            return
        await _execute_batch_items(
            batch_id=batch_id,
            job_id=job_id,
            target_item_ids=target_item_ids,
            regenerate_completed=regenerate_completed,
            force_cpu_override=force_cpu_override,
            progress_start=55.0,
        )
    except asyncio.CancelledError:
        await _mark_batch_cancelled(batch_id, job_id)
    finally:
        unregister_batch_job(job_id)
        _batch_active_child.pop(batch_id, None)
        _cancelled_batches.discard(batch_id)


async def reconcile_interrupted_auto_clip_batches(db: AsyncSession) -> Dict[str, int]:
    """Marks orphaned in-flight AI Auto Clips batches INTERRUPTED on startup without harming valid clips."""
    interrupted_batches = 0
    recovered_items = 0
    now = datetime.now(timezone.utc)

    stale_batches = (
        await db.execute(
            select(AutoClipBatch)
            .options(selectinload(AutoClipBatch.items))
            .where(AutoClipBatch.status.in_(_ACTIVE_BATCH_STATUSES))
        )
    ).scalars().all()

    for batch in stale_batches:
        batch.status = "INTERRUPTED"
        batch.current_stage = "Interrupted by restart; safe to retry"
        batch.error_message = batch.error_message or "Batch interrupted by application restart; completed clips preserved."
        batch.completed_at = batch.completed_at or now
        for item in batch.items:
            if item.status in ("GENERATING", "SUBTITLING"):
                item.status = "FAILED"
                item.error_message = "Clip generation interrupted by application restart; safe to retry."
                recovered_items += 1
        await _recount_batch_stats(db, batch)
        interrupted_batches += 1

    await db.commit()
    return {
        "interrupted_batches": interrupted_batches,
        "recovered_batch_items": recovered_items,
    }
