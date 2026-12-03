import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Tuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.core.exceptions import ConflictError, NotFoundError
from backend.app.models.audio_asset import AudioAsset
from backend.app.models.clip import Clip
from backend.app.models.processing_job import ProcessingJob

logger = logging.getLogger("clipsly.job_queue")


class JobQueueManager:
    """SQLite-backed sequential asyncio worker queue for long-running media processing jobs.
    Implements ADR-001 (SQLite-Backed Asyncio Worker Queue) and ADR-002 (Sequential Execution).

    Ensures:
    1. Exactly one heavy processing task executes at any given time.
    2. Jobs are persisted in SQLite (processing_jobs table) and tracked in an in-process asyncio.Queue.
    3. Queued and running jobs can be cancelled cleanly with immediate resource release.
    4. Safe shutdown lifecycle handling on application termination.
    """

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue[Tuple[str, str, Callable[..., Any], tuple, dict]]] = None
        self._lock: Optional[asyncio.Lock] = None
        self._worker_task: Optional[asyncio.Task] = None
        self._is_running: bool = False
        self._current_job_id: Optional[str] = None
        self._current_video_id: Optional[str] = None
        self._queued_video_ids: Set[str] = set()
        self._cancelled_job_ids: Set[str] = set()

    def _ensure_initialized(self) -> None:
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        if self._loop != current_loop or self._queue is None or self._lock is None:
            self._loop = current_loop
            self._queue = asyncio.Queue()
            self._lock = asyncio.Lock()
            self._worker_task = None
            self._is_running = False

    async def start(self) -> None:
        """Starts the sequential background worker loop."""
        self._ensure_initialized()
        async with self._lock:
            if self._is_running and self._worker_task and not self._worker_task.done():
                return
            self._is_running = True
            self._worker_task = asyncio.create_task(self._worker_loop(), name="clipsly_worker_loop")
            logger.info("Sequential JobQueue worker loop started.")

    async def stop(self) -> None:
        """Gracefully terminates the background worker loop and cancels any running job."""
        self._ensure_initialized()
        async with self._lock:
            if not self._is_running:
                return
            self._is_running = False

            # Cancel current active job if executing
            if self._current_job_id:
                logger.info("Application shutdown: cancelling active job %s", self._current_job_id)
                try:
                    async with AsyncSessionLocal() as session:
                        db_j = await session.get(ProcessingJob, self._current_job_id)
                        if db_j:
                            if db_j.job_type == "AUDIO_EXTRACTION":
                                from backend.app.services.audio_extraction import cancel_audio_extraction
                                await cancel_audio_extraction(self._current_job_id, session)
                            elif db_j.job_type == "TRANSCRIPTION":
                                from backend.app.services.transcription import cancel_transcription
                                await cancel_transcription(self._current_job_id, session)
                            elif db_j.job_type == "HIGHLIGHT_DETECTION":
                                from backend.app.services.highlight_detection import cancel_highlight_detection
                                await cancel_highlight_detection(self._current_job_id, session)
                            elif db_j.job_type == "CLIP_GENERATION":
                                from backend.app.services.clip_generation import cancel_clip_generation
                                await cancel_clip_generation(self._current_job_id, session)
                            elif db_j.job_type == "SUBTITLE_BURN_IN":
                                from backend.app.services.subtitles.burn_service import cancel_burn_in_by_job_id
                                await cancel_burn_in_by_job_id(self._current_job_id, session)
                            elif db_j.job_type == "AUTO_CLIP_BATCH":
                                from backend.app.services.auto_clips.orchestrator import cancel_auto_clip_batch_by_job_id
                                await cancel_auto_clip_batch_by_job_id(self._current_job_id, session)
                except Exception as e:
                    logger.warning("Error cancelling active job during shutdown: %s", e)

            if self._worker_task:
                self._worker_task.cancel()
                try:
                    await self._worker_task
                except asyncio.CancelledError:
                    pass
                self._worker_task = None

            logger.info("Sequential JobQueue worker loop stopped.")

    async def submit_job(
        self,
        job_id: str,
        video_id: str,
        handler: Callable[..., Any],
        job_args: tuple = (),
        job_kwargs: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Submits a job to the sequential processing queue.
        Enforces ADR-001 sequential processing and prevents competing concurrent jobs.
        """
        self._ensure_initialized()
        async with self._lock:
            # Check if this video already has a queued or running job
            if video_id in self._queued_video_ids or video_id == self._current_video_id:
                raise ConflictError(
                    f"A processing job is already queued or executing for video '{video_id}'.",
                    details={"video_id": video_id},
                )

            if not self._is_running or not self._worker_task or self._worker_task.done():
                self._is_running = True
                self._worker_task = asyncio.create_task(self._worker_loop(), name="clipsly_worker_loop")
                logger.info("JobQueue worker loop auto-started on submit.")

            self._queued_video_ids.add(video_id)
            kwargs = job_kwargs or {}
            await self._queue.put((job_id, video_id, handler, job_args, kwargs))
            logger.info("Job %s (%s) submitted to sequential queue (queue size: %d).", job_id, handler.__name__, self._queue.qsize())

    def is_video_active(self, video_id: str) -> bool:
        """Checks if a video currently has a queued or actively executing job."""
        return video_id in self._queued_video_ids or video_id == self._current_video_id

    async def cancel_job(self, job_id: str, db: AsyncSession) -> bool:
        """Cancels a job whether it is currently executing or still waiting in the queue."""
        self._ensure_initialized()
        job = await db.get(ProcessingJob, job_id)
        if not job:
            raise NotFoundError(f"Processing job with id '{job_id}' not found.")

        if job.status in ("COMPLETED", "FAILED", "CANCELLED"):
            raise ConflictError(f"Job '{job_id}' is already in terminal state '{job.status}'.")

        async with self._lock:
            from backend.app.services.audio_extraction import _active_processes, cancel_audio_extraction
            from backend.app.services.transcription import _active_jobs as active_transcription_jobs, cancel_transcription
            from backend.app.services.highlight_detection.detector import _active_jobs as active_highlight_jobs, cancel_highlight_detection
            from backend.app.services.clip_generation.generator import _active_processes as active_clip_processes, cancel_clip_generation
            from backend.app.services.subtitles.burn_service import (
                _active_proc_job_to_export as active_burn_proc_jobs,
                cancel_burn_in_by_job_id,
                mark_queued_burn_in_cancelled,
            )

            # Case 1: Job is currently executing (either tracked by queue or in active processes/jobs)
            if (
                self._current_job_id == job_id
                or job_id in _active_processes
                or job_id in active_transcription_jobs
                or job_id in active_highlight_jobs
                or job_id in active_clip_processes
                or job_id in active_burn_proc_jobs
            ):
                logger.info("Cancelling actively executing job %s", job_id)
                self._queued_video_ids.discard(job.video_id)
                if job.job_type == "AUDIO_EXTRACTION":
                    return await cancel_audio_extraction(job_id, db)
                elif job.job_type == "TRANSCRIPTION":
                    return await cancel_transcription(job_id, db)
                elif job.job_type == "HIGHLIGHT_DETECTION":
                    return await cancel_highlight_detection(job_id, db)
                elif job.job_type == "CLIP_GENERATION":
                    return await cancel_clip_generation(job_id, db)
                elif job.job_type == "SUBTITLE_BURN_IN":
                    return await cancel_burn_in_by_job_id(job_id, db)
                elif job.job_type == "AUTO_CLIP_BATCH":
                    from backend.app.services.auto_clips.orchestrator import cancel_auto_clip_batch_by_job_id
                    return await cancel_auto_clip_batch_by_job_id(job_id, db)
                else:
                    job.status = "CANCELLED"
                    job.current_step = "Cancelled by user"
                    job.completed_at = datetime.now(timezone.utc)
                    await db.commit()
                    return True

            # Case 2: Job is still queued waiting to run
            logger.info("Marking queued job %s as cancelled before execution", job_id)
            self._cancelled_job_ids.add(job_id)
            self._queued_video_ids.discard(job.video_id)

            if job.job_type == "SUBTITLE_BURN_IN":
                await mark_queued_burn_in_cancelled(job_id, db)
            elif job.job_type == "CLIP_GENERATION":
                from backend.app.services.clip_generation.generator import mark_queued_clip_cancelled
                await mark_queued_clip_cancelled(job.video_id, db)
            elif job.job_type == "AUTO_CLIP_BATCH":
                from backend.app.services.auto_clips.orchestrator import cancel_auto_clip_batch_by_job_id
                await cancel_auto_clip_batch_by_job_id(job_id, db)

            job.status = "CANCELLED"
            job.current_step = "Cancelled while queued"
            job.error_message = "Job was cancelled by user while waiting in queue."
            job.completed_at = datetime.now(timezone.utc)
            await db.commit()
            await db.refresh(job)
            return True

    async def _worker_loop(self) -> None:
        """The single, continuous sequential worker loop processing one job at a time."""
        logger.info("JobQueue worker loop is active and waiting for tasks.")
        while self._is_running:
            try:
                # Wait for next job item with timeout to allow checking self._is_running
                try:
                    job_id, video_id, handler, args, kwargs = await asyncio.wait_for(
                        self._queue.get(), timeout=1.0
                    )
                except asyncio.TimeoutError:
                    continue

                async with self._lock:
                    # Check if job was cancelled while waiting in queue
                    if job_id in self._cancelled_job_ids:
                        self._cancelled_job_ids.discard(job_id)
                        self._queued_video_ids.discard(video_id)
                        self._queue.task_done()
                        logger.info("Skipping queued job %s because it was cancelled.", job_id)
                        continue

                    # Also verify status from database while keeping video marked active until promoted
                    async with AsyncSessionLocal() as session:
                        db_job = await session.get(ProcessingJob, job_id)
                        if not db_job or db_job.status == "CANCELLED":
                            if db_job and db_job.job_type == "SUBTITLE_BURN_IN":
                                from backend.app.services.subtitles.burn_service import mark_queued_burn_in_cancelled
                                await mark_queued_burn_in_cancelled(job_id, session)
                                await session.commit()
                            elif db_job and db_job.job_type == "CLIP_GENERATION":
                                from backend.app.services.clip_generation.generator import mark_queued_clip_cancelled
                                await mark_queued_clip_cancelled(db_job.video_id, session)
                                await session.commit()
                            self._queued_video_ids.discard(video_id)
                            self._queue.task_done()
                            logger.info("Skipping queued job %s (DB status is terminal or missing).", job_id)
                            continue

                    self._current_job_id = job_id
                    self._current_video_id = video_id
                    self._queued_video_ids.discard(video_id)

                logger.info("Starting execution of queued job %s for video %s", job_id, video_id)
                try:
                    await handler(*args, **kwargs)
                    logger.info("Completed execution of job %s", job_id)
                except Exception as exc:
                    logger.error("Job %s execution failed: %s", job_id, exc)
                finally:
                    async with self._lock:
                        self._current_job_id = None
                        self._current_video_id = None
                    self._queue.task_done()

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Unexpected error in JobQueue worker loop: %s", e)
                await asyncio.sleep(0.5)


async def reconcile_interrupted_startup_state(db: AsyncSession) -> Dict[str, int]:
    """Reconciles non-export queued/processing DB records and leftover temp files on startup.

    Runs prior to JobQueueManager worker start:
    - Purges interrupted `upload_*.tmp` and `temp_*.wav` scratch files from `TEMP_DIR`.
    - Transitions stale `PENDING`/`QUEUED`/`PROCESSING` `ProcessingJob` rows to `INTERRUPTED`.
    - Marks interrupted `AudioAsset(status='PROCESSING')` rows as `FAILED`.
    - Marks interrupted `Clip(status in ('QUEUED', 'PROCESSING'))` rows as `FAILED` while
      preserving valid prior `output_path` and `rendered_*` fields on disk.
    - Leaves existing `COMPLETED`, `FAILED`, `CANCELLED`, `DRAFT`, `READY`, and valid files untouched.
    """
    purged_temp_files = 0
    interrupted_jobs = 0
    recovered_audio_assets = 0
    recovered_clips = 0

    settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    for scratch_file in list(settings.TEMP_DIR.glob("upload_*.tmp")) + list(settings.TEMP_DIR.glob("temp_*.wav")):
        if scratch_file.is_file():
            try:
                scratch_file.unlink()
                purged_temp_files += 1
            except OSError:
                pass

    now = datetime.now(timezone.utc)
    stale_jobs = (
        await db.execute(
            select(ProcessingJob).where(ProcessingJob.status.in_(("PENDING", "QUEUED", "PROCESSING")))
        )
    ).scalars().all()
    for pjob in stale_jobs:
        pjob.status = "INTERRUPTED"
        pjob.current_step = "Interrupted"
        pjob.error_message = pjob.error_message or "Processing interrupted by application restart; safe to retry."
        pjob.process_pid = None
        pjob.completed_at = pjob.completed_at or now
        interrupted_jobs += 1

    stale_audio = (
        await db.execute(
            select(AudioAsset).where(AudioAsset.status == "PROCESSING")
        )
    ).scalars().all()
    for asset in stale_audio:
        asset.status = "FAILED"
        asset.error_message = "Audio extraction interrupted by application restart; safe to re-extract."
        recovered_audio_assets += 1

    storage_root = settings.STORAGE_DIR.resolve()
    workspace_root = storage_root.parent
    stale_clips = (
        await db.execute(
            select(Clip).where(Clip.status.in_(("QUEUED", "PROCESSING")))
        )
    ).scalars().all()
    for clip in stale_clips:
        clip.status = "FAILED"
        clip.error_message = "Clip generation interrupted by application restart; safe to re-render."
        has_valid_prior_file = False
        if clip.output_path:
            p = Path(clip.output_path)
            if not p.is_absolute():
                p = workspace_root / clip.output_path
            try:
                resolved = p.resolve()
                has_valid_prior_file = (
                    resolved.is_relative_to(storage_root)
                    and resolved.is_file()
                    and resolved.stat().st_size > 0
                )
            except OSError:
                has_valid_prior_file = False
        if not has_valid_prior_file:
            clip.output_path = None
            clip.output_filename = None
        recovered_clips += 1

    from backend.app.services.auto_clips.orchestrator import reconcile_interrupted_auto_clip_batches
    from backend.app.services.publishing.publish_orchestrator import reconcile_interrupted_publish_jobs

    await db.commit()
    batch_recovery = await reconcile_interrupted_auto_clip_batches(db)
    publish_recovery = await reconcile_interrupted_publish_jobs(db)
    return {
        "purged_temp_files": purged_temp_files,
        "interrupted_jobs": interrupted_jobs,
        "recovered_audio_assets": recovered_audio_assets,
        "recovered_clips": recovered_clips,
        **batch_recovery,
        **publish_recovery,
    }


# Global singleton instance
job_queue = JobQueueManager()
