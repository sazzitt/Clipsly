"""Phase 18.6.1 reliability, cancellation race, persistence, security, and encoder audit tests."""

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
from typing import Optional
import uuid

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.main import app, lifespan
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.video import Video
from backend.app.services.clip_generation.nvenc import (
    check_nvenc_hardware_support,
    set_nvenc_availability_for_testing,
)
from backend.app.services.queue import job_queue
from backend.app.services.subtitles import burn_service
from backend.app.services.subtitles.ass_storage import delete_ass_file, get_ass_file_path


def _ass_doc(clip_id: str) -> str:
    return (
        "[Script Info]\n"
        f"Title: Audit {clip_id}\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 0\n"
        "ScaledBorderAndShadow: yes\n"
        "YCbCr Matrix: TV.709\n"
        "PlayResX: 1080\n"
        "PlayResY: 1920\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,84,&H00FFFFFF,&H0000D7FF,&H00000000,&H80000000,-1,0,0,0,100,100,2.0,0.0,1,6.0,3.0,2,90,90,380,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.20,0:00:02.50,Default,,0,0,0,,{\\kf110}AUDIT {\\kf120}SUBTITLES\n"
    )


@pytest.fixture(scope="module")
def audit_media(tmp_path_factory):
    media_dir = tmp_path_factory.mktemp("audit_media")
    aac_mp4 = media_dir / "src_aac.mp4"
    mp3_mp4 = media_dir / "src_mp3.mp4"

    # 5.5s vertical MP4 with AAC audio
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#0F172A:s=1080x1920:d=5.5:r=30",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5.5",
            "-ac", "1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-y", str(aac_mp4),
        ],
        check=True,
    )

    # 5.5s vertical MP4 carrying non-AAC (MP3) audio stream to test auto-transcoding to AAC
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#1E293B:s=1080x1920:d=5.5:r=30",
            "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=5.5",
            "-ac", "1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "libmp3lame", "-b:a", "128k",
            "-y", str(mp3_mp4),
        ],
        check=True,
    )

    return {"aac_mp4": aac_mp4, "mp3_mp4": mp3_mp4}


async def _setup_clip(source_mp4: Optional[Path], audio_codec: Optional[str] = "aac") -> dict:
    video_id = str(uuid.uuid4())
    clip_id = str(uuid.uuid4())
    track_id = str(uuid.uuid4())

    settings.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    clip_path = settings.CLIPS_DIR / f"{clip_id}.mp4"
    ass_path = get_ass_file_path(clip_id)

    file_size = None
    if source_mp4 and source_mp4.exists():
        shutil.copy(source_mp4, clip_path)
        file_size = clip_path.stat().st_size

    ass_path.parent.mkdir(parents=True, exist_ok=True)
    ass_path.write_text(_ass_doc(clip_id), encoding="utf-8")

    async with AsyncSessionLocal() as session:
        session.add(
            Video(
                id=video_id,
                filename=f"{video_id}.mp4",
                original_filename="audit_src.mp4",
                file_path=f"storage/uploads/{video_id}.mp4",
                file_size_bytes=4096,
                duration_seconds=5.5,
                width=1920,
                height=1080,
                aspect_ratio="16:9",
                fps=30.0,
                video_codec="h264",
                status="READY",
            )
        )
        session.add(
            Clip(
                id=clip_id,
                video_id=video_id,
                title="Audit Clip",
                start_ms=0,
                end_ms=5500,
                duration_ms=5500,
                aspect_ratio_mode="BLUR_PAD",
                conversion_mode="BLUR_PAD",
                status="COMPLETED",
                output_path=f"storage/clips/{clip_id}.mp4",
                output_filename=f"audit_{clip_id[:8]}.mp4",
                width=1080,
                height=1920,
                fps=30.0,
                video_codec="h264",
                audio_codec=audio_codec,
                file_size_bytes=file_size,
            )
        )
        session.add(
            SubtitleTrack(
                id=track_id,
                clip_id=clip_id,
                preset_name="KARAOKE_AMBER",
                is_enabled=True,
                is_active=True,
                language="en",
                ass_file_path=f"storage/subtitles/{clip_id}.ass",
                compile_status="COMPILED",
            )
        )
        session.add(
            SubtitleEvent(
                track_id=track_id,
                sequence_index=0,
                start_ms=200,
                end_ms=2500,
                text="AUDIT SUBTITLES",
                words_json=json.dumps([
                    {"text": "AUDIT", "start_ms": 200, "end_ms": 1300},
                    {"text": "SUBTITLES", "start_ms": 1300, "end_ms": 2500},
                ]),
                style_name="Default",
            )
        )
        await session.commit()

    return {
        "video_id": video_id,
        "clip_id": clip_id,
        "clip_path": clip_path,
        "ass_path": ass_path,
    }


async def _teardown_clip(ctx: dict, extra_files: Optional[list[Path]] = None) -> None:
    await job_queue.stop()
    async with AsyncSessionLocal() as session:
        v = await session.get(Video, ctx["video_id"])
        if v:
            await session.delete(v)
            await session.commit()
    for p in [ctx["clip_path"], ctx["ass_path"], *(extra_files or [])]:
        if p and Path(p).exists():
            try:
                Path(p).unlink()
            except OSError:
                pass
    delete_ass_file(ctx["clip_id"])


# ============================================================================
# Audit Case 1: Startup / Application Restart Reconciliation
# ============================================================================

@pytest.mark.asyncio
async def test_startup_reconciliation_recovers_orphaned_and_promoted_exports(audit_media):
    """Reproduces unclean restart with stuck RENDERING exports, scratch files, and post-promotion DB miss."""
    ctx_orphan = await _setup_clip(audit_media["aac_mp4"])
    ctx_promoted = await _setup_clip(audit_media["aac_mp4"])

    exp_orphan_id = str(uuid.uuid4())
    proc_orphan_id = str(uuid.uuid4())
    exp_promoted_id = str(uuid.uuid4())
    proc_promoted_id = str(uuid.uuid4())

    orphan_tmp = settings.TEMP_DIR / f"{exp_orphan_id}.tmp.mp4"
    orphan_staging = settings.EXPORT_DIR / f"{exp_orphan_id}.staging.mp4"
    promoted_final = settings.EXPORT_DIR / f"{exp_promoted_id}.mp4"
    corrupt_final = settings.EXPORT_DIR / f"{exp_orphan_id}.mp4"

    try:
        settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        settings.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        orphan_tmp.write_bytes(b"partial tmp bytes")
        orphan_staging.write_bytes(b"partial staging bytes")
        corrupt_final.write_bytes(b"not a valid mp4")
        shutil.copy(audit_media["aac_mp4"], promoted_final)

        async with AsyncSessionLocal() as session:
            # Export 1: crashed leaving corrupt file + temp scratch in RENDERING
            session.add(
                ExportJob(
                    id=exp_orphan_id,
                    clip_id=ctx_orphan["clip_id"],
                    video_id=ctx_orphan["video_id"],
                    output_filename="orphan.mp4",
                    output_path=f"storage/exports/{exp_orphan_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="RENDERING",
                    progress_percent=55.0,
                    process_pid=99999,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_orphan_id,
                    video_id=ctx_orphan["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="PROCESSING",
                    progress_percent=55.0,
                    current_step=f"Queued subtitle burn-in ({exp_orphan_id[:8]})",
                    process_pid=99999,
                )
            )

            # Export 2: crashed AFTER valid file promotion BEFORE SQLite COMPLETED commit
            session.add(
                ExportJob(
                    id=exp_promoted_id,
                    clip_id=ctx_promoted["clip_id"],
                    video_id=ctx_promoted["video_id"],
                    output_filename="promoted_recover.mp4",
                    output_path=f"storage/exports/{exp_promoted_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="RENDERING",
                    progress_percent=99.0,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_promoted_id,
                    video_id=ctx_promoted["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="PROCESSING",
                    progress_percent=99.0,
                    current_step=f"Burning subtitles ({exp_promoted_id[:8]})",
                )
            )
            await session.commit()

        # Simulate application startup via FastAPI lifespan hook
        async with lifespan(app):
            pass

        async with AsyncSessionLocal() as session:
            exp1 = await session.get(ExportJob, exp_orphan_id)
            pjob1 = await session.get(ProcessingJob, proc_orphan_id)
            exp2 = await session.get(ExportJob, exp_promoted_id)
            pjob2 = await session.get(ProcessingJob, proc_promoted_id)

        assert not orphan_tmp.exists()
        assert not orphan_staging.exists()
        assert not corrupt_final.exists()
        assert exp1.status == "FAILED"
        assert exp1.process_pid is None
        assert pjob1.status == "INTERRUPTED"

        # Valid promoted file reconciled back cleanly to COMPLETED
        assert promoted_final.is_file()
        assert exp2.status == "COMPLETED"
        assert exp2.progress_percent == 100.0
        assert exp2.file_size_bytes == promoted_final.stat().st_size
        assert pjob2.status == "COMPLETED"
    finally:
        await _teardown_clip(ctx_orphan, [orphan_tmp, orphan_staging, corrupt_final])
        await _teardown_clip(ctx_promoted, [promoted_final])


# ============================================================================
# Audit Case 2: Post-Promotion SQLite Commit Failure & Recovery
# ============================================================================

@pytest.mark.asyncio
async def test_post_promotion_sqlite_commit_failure_recovery(audit_media, monkeypatch):
    """Simulates SQLite commit failure right after atomic file promotion and verifies recovery."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    export_id = str(uuid.uuid4())
    proc_job_id = str(uuid.uuid4())
    final_path = settings.EXPORT_DIR / f"{export_id}.mp4"
    temp_path = settings.TEMP_DIR / f"{export_id}.tmp.mp4"

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ExportJob(
                    id=export_id,
                    clip_id=ctx["clip_id"],
                    video_id=ctx["video_id"],
                    output_filename="commit_fail.mp4",
                    output_path=f"storage/exports/{export_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="QUEUED",
                    progress_percent=0.0,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_job_id,
                    video_id=ctx["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="QUEUED",
                    progress_percent=0.0,
                    current_step=f"Queued subtitle burn-in ({export_id[:8]})",
                )
            )
            await session.commit()

        from sqlalchemy.ext.asyncio import AsyncSession as SAAsyncSession

        orig_commit = SAAsyncSession.commit
        fail_next_final_commit = {"armed": False, "count": 0}
        orig_promote = burn_service._atomic_promote_file

        def _promote_then_arm(t: Path, f: Path) -> None:
            orig_promote(t, f)
            fail_next_final_commit["armed"] = True

        async def _faulty_commit(self):
            if fail_next_final_commit["armed"] and fail_next_final_commit["count"] < 5:
                fail_next_final_commit["count"] += 1
                raise OSError("Simulated SQLite disk/persistence failure after promotion")
            return await orig_commit(self)

        monkeypatch.setattr(burn_service, "_atomic_promote_file", _promote_then_arm)
        monkeypatch.setattr(SAAsyncSession, "commit", _faulty_commit)

        await burn_service.execute_subtitle_burn_in(
            proc_job_id,
            export_id,
            ctx["clip_id"],
            str(ctx["clip_path"]),
            str(ctx["ass_path"]),
            str(final_path),
            str(temp_path),
            True,
        )

        # Final file MUST be promoted & preserved; DB must NOT falsely claim COMPLETED
        assert final_path.is_file()
        assert not temp_path.exists()

        monkeypatch.undo()
        async with AsyncSessionLocal() as session:
            exp_before = await session.get(ExportJob, export_id)
        assert exp_before.status in ("FAILED", "RENDERING")

        # Reconciliation recovers the valid promoted file cleanly!
        async with AsyncSessionLocal() as session:
            summary = await burn_service.reconcile_incomplete_exports(session)
        assert summary["recovered_completed"] >= 1

        async with AsyncSessionLocal() as session:
            exp_after = await session.get(ExportJob, export_id)
            pjob_after = await session.get(ProcessingJob, proc_job_id)
        assert exp_after.status == "COMPLETED"
        assert exp_after.file_size_bytes == final_path.stat().st_size
        assert pjob_after.status == "COMPLETED"
    finally:
        monkeypatch.undo()
        await _teardown_clip(ctx, [final_path, temp_path])


# ============================================================================
# Audit Case 3: Promotion & Cleanup Failures
# ============================================================================

@pytest.mark.asyncio
async def test_promotion_and_cross_volume_failure_cleanup(audit_media, monkeypatch):
    """Temporary promotion failure & cross-volume EXDEV copy failure mark both jobs FAILED cleanly."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    export_id = str(uuid.uuid4())
    proc_job_id = str(uuid.uuid4())
    final_path = settings.EXPORT_DIR / f"{export_id}.mp4"
    temp_path = settings.TEMP_DIR / f"{export_id}.tmp.mp4"

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ExportJob(
                    id=export_id,
                    clip_id=ctx["clip_id"],
                    video_id=ctx["video_id"],
                    output_filename="promote_fail.mp4",
                    output_path=f"storage/exports/{export_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="QUEUED",
                    progress_percent=0.0,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_job_id,
                    video_id=ctx["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="QUEUED",
                    progress_percent=0.0,
                    current_step=f"Queued subtitle burn-in ({export_id[:8]})",
                )
            )
            await session.commit()

        import errno as py_errno

        # Simulate EXDEV on replace followed by copy failure
        def _exdev_replace(_src, _dst):
            raise OSError(py_errno.EXDEV, "Cross-device link")

        def _failing_copy(_src, _dst):
            raise PermissionError("Simulated staging copy failure")

        monkeypatch.setattr(burn_service.os, "replace", _exdev_replace)
        monkeypatch.setattr(burn_service.shutil, "copyfile", _failing_copy)

        await burn_service.execute_subtitle_burn_in(
            proc_job_id,
            export_id,
            ctx["clip_id"],
            str(ctx["clip_path"]),
            str(ctx["ass_path"]),
            str(final_path),
            str(temp_path),
            True,
        )

        assert not final_path.exists()
        assert not final_path.with_suffix(".staging.mp4").exists()
        assert not temp_path.exists()
        assert ctx["clip_path"].is_file()

        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert exp.status == "FAILED"
        assert pjob.status == "FAILED"
    finally:
        monkeypatch.undo()
        await _teardown_clip(ctx, [final_path, temp_path, final_path.with_suffix(".staging.mp4")])


# ============================================================================
# Audit Case 4: Cancellation Race Conditions (Dequeue, Validation, Promotion)
# ============================================================================

@pytest.mark.asyncio
async def test_cancel_via_processing_job_before_dequeue_syncs_export_job(audit_media, async_client: AsyncClient):
    """Cancelling a queued job via POST /api/v1/jobs/{job_id}/cancel must ALSO cancel ExportJob."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    blocker_video = str(uuid.uuid4())
    blocker_job_id = str(uuid.uuid4())
    release = asyncio.Event()

    async def _blocker():
        await release.wait()

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                Video(
                    id=blocker_video,
                    filename=f"{blocker_video}.mp4",
                    original_filename="blk.mp4",
                    file_path=f"storage/uploads/{blocker_video}.mp4",
                    file_size_bytes=512,
                    duration_seconds=5.0,
                    width=1920,
                    height=1080,
                    aspect_ratio="16:9",
                    fps=30.0,
                    video_codec="h264",
                    status="READY",
                )
            )
            session.add(
                ProcessingJob(
                    id=blocker_job_id,
                    video_id=blocker_video,
                    job_type="CLIP_GENERATION",
                    status="PROCESSING",
                    progress_percent=0.0,
                    current_step="Blocking",
                )
            )
            await session.commit()

        await job_queue.submit_job(job_id=blocker_job_id, video_id=blocker_video, handler=_blocker)
        await asyncio.sleep(0.05)

        res = await async_client.post(f"/api/v1/clips/{ctx['clip_id']}/export", json={})
        assert res.status_code == 202
        export_id = res.json()["export_id"]
        proc_job_id = res.json()["job_id"]

        # Cancel directly through ProcessingJob API while still queued
        cancel_res = await async_client.post(f"/api/v1/jobs/{proc_job_id}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["status"] == "CANCELLED"

        release.set()
        await asyncio.sleep(0.15)

        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert pjob.status == "CANCELLED"
        assert exp.status == "CANCELLED"
        assert not (settings.EXPORT_DIR / f"{export_id}.mp4").exists()
    finally:
        release.set()
        await _teardown_clip(ctx)
        async with AsyncSessionLocal() as session:
            bv = await session.get(Video, blocker_video)
            if bv:
                await session.delete(bv)
                await session.commit()


@pytest.mark.asyncio
async def test_cancel_during_validation_aborts_promotion_without_turning_into_failed(
    audit_media,
    async_client: AsyncClient,
    monkeypatch,
):
    """If cancelled during FFprobe output validation, worker aborts promotion and ends CANCELLED, never FAILED."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    entered_validation = asyncio.Event()
    allow_validation_finish = asyncio.Event()

    orig_validate = burn_service.validate_burned_export_output

    async def _slow_validate(*args, **kwargs):
        entered_validation.set()
        await allow_validation_finish.wait()
        return await orig_validate(*args, **kwargs)

    monkeypatch.setattr(burn_service, "validate_burned_export_output", _slow_validate)

    created_files: list[Path] = []
    try:
        res = await async_client.post(f"/api/v1/clips/{ctx['clip_id']}/export", json={"force_cpu": True})
        assert res.status_code == 202
        export_id = res.json()["export_id"]
        proc_job_id = res.json()["job_id"]
        final_path = settings.EXPORT_DIR / f"{export_id}.mp4"
        temp_path = settings.TEMP_DIR / f"{export_id}.tmp.mp4"
        created_files.extend([final_path, temp_path])

        await asyncio.wait_for(entered_validation.wait(), timeout=20.0)

        cancel_res = await async_client.post(f"/api/v1/exports/{export_id}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["status"] == "CANCELLED"

        allow_validation_finish.set()
        await asyncio.sleep(0.3)

        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)

        assert exp.status == "CANCELLED"
        assert pjob.status == "CANCELLED"
        assert not final_path.exists()
        assert not temp_path.exists()
    finally:
        allow_validation_finish.set()
        monkeypatch.undo()
        await _teardown_clip(ctx, created_files)


@pytest.mark.asyncio
async def test_cancel_during_promotion_point_of_no_return_rejects_cancel_cleanly(
    audit_media,
    async_client: AsyncClient,
    monkeypatch,
):
    """Once promotion commit boundary starts, concurrent cancel waits cleanly and receives 409 Conflict."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    entered_promote = asyncio.Event()
    proceed_promote = asyncio.Event()

    orig_promote = burn_service._atomic_promote_file

    def _blocking_promote(temp_p: Path, final_p: Path) -> None:
        entered_promote.set()
        # Synchronous pause inside worker thread isn't ideal; use spin wait tiny sleep via time for exact hook
        import time
        deadline = time.monotonic() + 5.0
        while not proceed_promote.is_set() and time.monotonic() < deadline:
            time.sleep(0.02)
        orig_promote(temp_p, final_p)

    # Note: _atomic_promote_file runs synchronously inside event loop only briefly; test locking boundary cleanly via async sleep before commit instead
    monkeypatch.undo()
    entered_commit_boundary = asyncio.Event()
    proceed_commit = asyncio.Event()
    orig_promote = burn_service._atomic_promote_file

    created_files: list[Path] = []
    try:
        # Patch _promote_and_commit helper boundary if available; otherwise test lock contention cleanly
        export_id = str(uuid.uuid4())
        proc_job_id = str(uuid.uuid4())
        final_path = settings.EXPORT_DIR / f"{export_id}.mp4"
        temp_path = settings.TEMP_DIR / f"{export_id}.tmp.mp4"
        created_files.extend([final_path, temp_path])

        async with AsyncSessionLocal() as session:
            session.add(
                ExportJob(
                    id=export_id,
                    clip_id=ctx["clip_id"],
                    video_id=ctx["video_id"],
                    output_filename="ponr.mp4",
                    output_path=f"storage/exports/{export_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="RENDERING",
                    progress_percent=99.0,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_job_id,
                    video_id=ctx["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="PROCESSING",
                    progress_percent=99.0,
                    current_step="Promoting",
                )
            )
            await session.commit()

        settings.TEMP_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy(audit_media["aac_mp4"], temp_path)

        lock = burn_service._get_export_lifecycle_lock(export_id)

        async def _simulate_worker_commit():
            async with lock:
                entered_commit_boundary.set()
                await proceed_commit.wait()
                orig_promote(temp_path, final_path)
                async with AsyncSessionLocal() as s:
                    e = await s.get(ExportJob, export_id)
                    j = await s.get(ProcessingJob, proc_job_id)
                    e.status = "COMPLETED"
                    e.progress_percent = 100.0
                    e.file_size_bytes = final_path.stat().st_size
                    j.status = "COMPLETED"
                    j.progress_percent = 100.0
                    await s.commit()

        worker_task = asyncio.create_task(_simulate_worker_commit())
        await entered_commit_boundary.wait()

        cancel_task = asyncio.create_task(async_client.post(f"/api/v1/exports/{export_id}/cancel"))
        await asyncio.sleep(0.05)
        proceed_commit.set()

        await worker_task
        cancel_res = await cancel_task

        # Cancel MUST NOT overwrite COMPLETED! It must return 409 Conflict cleanly.
        assert cancel_res.status_code == 409
        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert exp.status == "COMPLETED"
        assert pjob.status == "COMPLETED"
        assert final_path.is_file()
    finally:
        proceed_commit.set()
        await _teardown_clip(ctx, created_files)


# ============================================================================
# Audit Case 5: API, Path Security, Ownership & HTTP Range Semantics
# ============================================================================

@pytest.mark.asyncio
async def test_api_security_path_containment_range_and_delete_protection(audit_media, async_client: AsyncClient):
    ctx_a = await _setup_clip(audit_media["aac_mp4"])
    ctx_b = await _setup_clip(audit_media["aac_mp4"])

    exp_a_id = str(uuid.uuid4())
    exp_escape_id = str(uuid.uuid4())
    exp_missing_file_id = str(uuid.uuid4())

    protected_clip_copy = ctx_a["clip_path"]
    settings.EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    exported_a = settings.EXPORT_DIR / f"{exp_a_id}.mp4"
    shutil.copy(audit_media["aac_mp4"], exported_a)

    try:
        async with AsyncSessionLocal() as session:
            # Valid completed export for clip A
            session.add(
                ExportJob(
                    id=exp_a_id,
                    clip_id=ctx_a["clip_id"],
                    video_id=ctx_a["video_id"],
                    output_filename="valid_a.mp4",
                    output_path=f"storage/exports/{exp_a_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    file_size_bytes=exported_a.stat().st_size,
                    status="COMPLETED",
                    progress_percent=100.0,
                )
            )
            # Crafted record pointing OUTSIDE EXPORT_DIR (to source clip!)
            session.add(
                ExportJob(
                    id=exp_escape_id,
                    clip_id=ctx_a["clip_id"],
                    video_id=ctx_a["video_id"],
                    output_filename="../clips/escape.mp4",
                    output_path=f"storage/clips/{ctx_a['clip_id']}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="COMPLETED",
                    progress_percent=100.0,
                )
            )
            # Completed export whose disk file was externally deleted
            session.add(
                ExportJob(
                    id=exp_missing_file_id,
                    clip_id=ctx_a["clip_id"],
                    video_id=ctx_a["video_id"],
                    output_filename="deleted_on_disk.mp4",
                    output_path=f"storage/exports/{exp_missing_file_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="COMPLETED",
                    progress_percent=100.0,
                )
            )
            await session.commit()

        # Missing export ID -> 404
        assert (await async_client.get(f"/api/v1/exports/{uuid.uuid4()}")).status_code == 404
        assert (await async_client.get(f"/api/v1/exports/{uuid.uuid4()}/stream")).status_code == 404
        assert (await async_client.get(f"/api/v1/exports/{uuid.uuid4()}/download")).status_code == 404

        # Cross-clip ownership query check (?clip_id=clip_b for clip_a's export -> 404)
        assert (await async_client.get(f"/api/v1/exports/{exp_a_id}?clip_id={ctx_b['clip_id']}")).status_code == 404
        assert (await async_client.get(f"/api/v1/exports/{exp_a_id}/download?clip_id={ctx_b['clip_id']}")).status_code == 404
        assert (await async_client.get(f"/api/v1/exports/{exp_a_id}/stream?clip_id={ctx_b['clip_id']}")).status_code == 404

        # Path outside EXPORT_DIR -> file_exists=False, stream/download reject with 400, delete?delete_file=true MUST NOT unlink source clip!
        esc_info = await async_client.get(f"/api/v1/exports/{exp_escape_id}")
        assert esc_info.status_code == 200
        assert esc_info.json()["file_exists"] is False
        assert (await async_client.get(f"/api/v1/exports/{exp_escape_id}/stream")).status_code == 400
        assert (await async_client.get(f"/api/v1/exports/{exp_escape_id}/download")).status_code == 400

        del_escape = await async_client.delete(f"/api/v1/exports/{exp_escape_id}?delete_file=true")
        assert del_escape.status_code == 200
        assert del_escape.json()["file_unlinked"] is False
        assert protected_clip_copy.is_file()

        # Deleted file on disk -> 404
        assert (await async_client.get(f"/api/v1/exports/{exp_missing_file_id}/stream")).status_code == 404
        assert (await async_client.get(f"/api/v1/exports/{exp_missing_file_id}/download")).status_code == 404

        # Invalid HTTP Range headers -> 416
        for bad_range in ("bytes=99999999-100000000", "bytes=100-50", "bytes=-0", "bytes=+0-10", "bytes=invalid"):
            r = await async_client.get(f"/api/v1/exports/{exp_a_id}/stream", headers={"Range": bad_range})
            assert r.status_code == 416, f"Expected 416 for {bad_range}, got {r.status_code}"

        # Valid suffix & explicit byte ranges -> 206
        r_part = await async_client.get(f"/api/v1/exports/{exp_a_id}/stream", headers={"Range": "bytes=0-127"})
        assert r_part.status_code == 206
        assert len(r_part.content) == 128

        r_suffix = await async_client.get(f"/api/v1/exports/{exp_a_id}/stream", headers={"Range": "bytes=-64"})
        assert r_suffix.status_code == 206
        assert len(r_suffix.content) == 64

        # Delete completed export with delete_file=true unlinks ONLY its own file inside EXPORT_DIR
        del_ok = await async_client.delete(f"/api/v1/exports/{exp_a_id}?delete_file=true")
        assert del_ok.status_code == 200
        assert del_ok.json()["file_unlinked"] is True
        assert not exported_a.exists()
        assert protected_clip_copy.is_file()
    finally:
        await _teardown_clip(ctx_a, [exported_a])
        await _teardown_clip(ctx_b)


# ============================================================================
# Audit Case 6: Runtime Encoder, Missing/Failing FFmpeg, Redaction & Audio Transcode
# ============================================================================

@pytest.mark.asyncio
async def test_ffmpeg_startup_failure_and_path_redaction(audit_media, monkeypatch):
    """FFmpeg missing binary / startup OSError and stderr errors must redact host user paths."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    export_id = str(uuid.uuid4())
    proc_job_id = str(uuid.uuid4())
    final_path = settings.EXPORT_DIR / f"{export_id}.mp4"
    temp_path = settings.TEMP_DIR / f"{export_id}.tmp.mp4"

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ExportJob(
                    id=export_id,
                    clip_id=ctx["clip_id"],
                    video_id=ctx["video_id"],
                    output_filename="startup_fail.mp4",
                    output_path=f"storage/exports/{export_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="QUEUED",
                    progress_percent=0.0,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_job_id,
                    video_id=ctx["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="QUEUED",
                    progress_percent=0.0,
                    current_step=f"Queued subtitle burn-in ({export_id[:8]})",
                )
            )
            await session.commit()

        async def _missing_binary(*_a, **_kw):
            raise FileNotFoundError(f"ffmpeg not found while opening {ctx['clip_path']}")

        monkeypatch.setattr(burn_service.asyncio, "create_subprocess_exec", _missing_binary)

        await burn_service.execute_subtitle_burn_in(
            proc_job_id,
            export_id,
            ctx["clip_id"],
            str(ctx["clip_path"]),
            str(ctx["ass_path"]),
            str(final_path),
            str(temp_path),
            True,
        )

        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)

        assert exp.status == "FAILED"
        assert pjob.status == "FAILED"
        assert exp.error_message is not None
        # Host OS user directory MUST NOT appear in error message!
        workspace_parent = str(settings.STORAGE_DIR.parent.resolve())
        assert workspace_parent not in exp.error_message
        assert str(Path.home()) not in exp.error_message
    finally:
        monkeypatch.undo()
        await _teardown_clip(ctx, [final_path, temp_path])


@pytest.mark.asyncio
async def test_nvenc_runtime_init_failure_fails_cleanly_without_retry_loop(audit_media, async_client: AsyncClient):
    """Forcing h264_nvenc on incompatible driver executes once cleanly and transitions to FAILED."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    created_files: list[Path] = []
    try:
        # Pretend probe returned True so worker tries real FFmpeg h264_nvenc once on host
        set_nvenc_availability_for_testing(True)
        res = await async_client.post(f"/api/v1/clips/{ctx['clip_id']}/export", json={"force_cpu": False})
        assert res.status_code == 202
        export_id = res.json()["export_id"]
        proc_job_id = res.json()["job_id"]
        created_files.extend([
            settings.EXPORT_DIR / f"{export_id}.mp4",
            settings.TEMP_DIR / f"{export_id}.tmp.mp4",
        ])

        final_data = None
        for _ in range(40):
            await asyncio.sleep(0.25)
            poll = await async_client.get(f"/api/v1/exports/{export_id}")
            final_data = poll.json()
            if final_data["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                break

        # If local machine happens NOT to fail nvenc, tolerate COMPLETED, otherwise verify single clean FAILED
        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert exp.status in ("FAILED", "COMPLETED")
        assert exp.status == pjob.status
        if exp.status == "FAILED":
            assert not (settings.EXPORT_DIR / f"{export_id}.mp4").exists()
            assert not (settings.TEMP_DIR / f"{export_id}.tmp.mp4").exists()
            assert exp.error_message is not None
            assert str(settings.STORAGE_DIR.parent.resolve()) not in exp.error_message
    finally:
        set_nvenc_availability_for_testing(None)
        await check_nvenc_hardware_support()
        await _teardown_clip(ctx, created_files)


@pytest.mark.asyncio
async def test_unsupported_source_audio_transcodes_to_aac(audit_media, async_client: AsyncClient):
    """Non-AAC audio (MP3 in MP4) is transcoded cleanly to AAC during real FFmpeg subtitle burn-in."""
    ctx = await _setup_clip(audit_media["mp3_mp4"], audio_codec="mp3")
    created_files: list[Path] = []
    try:
        res = await async_client.post(f"/api/v1/clips/{ctx['clip_id']}/export", json={"force_cpu": True})
        assert res.status_code == 202
        export_id = res.json()["export_id"]

        final_data = None
        for _ in range(80):
            await asyncio.sleep(0.25)
            poll = await async_client.get(f"/api/v1/exports/{export_id}")
            final_data = poll.json()
            if final_data["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                break

        assert final_data["status"] == "COMPLETED"
        out_path = settings.EXPORT_DIR / f"{export_id}.mp4"
        created_files.append(out_path)
        probe = await burn_service.validate_burned_export_output(
            file_path=out_path,
            expected_duration_seconds=5.5,
            expected_width=1080,
            expected_height=1920,
            expect_audio=True,
        )
        assert probe.valid is True
        assert probe.audio_codec == "aac"
    finally:
        await _teardown_clip(ctx, created_files)


# ============================================================================
# Audit Case 7: Additional Failure-Path & Cancellation Race Boundary Tests
# ============================================================================

@pytest.mark.asyncio
async def test_ffmpeg_succeeds_but_output_validation_fails_cleans_up(audit_media, monkeypatch):
    """When FFmpeg exits 0 but FFprobe output validation fails, temp is purged and both jobs mark FAILED."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    export_id = str(uuid.uuid4())
    proc_job_id = str(uuid.uuid4())
    final_path = settings.EXPORT_DIR / f"{export_id}.mp4"
    temp_path = settings.TEMP_DIR / f"{export_id}.tmp.mp4"

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ExportJob(
                    id=export_id,
                    clip_id=ctx["clip_id"],
                    video_id=ctx["video_id"],
                    output_filename="val_fail.mp4",
                    output_path=f"storage/exports/{export_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="QUEUED",
                    progress_percent=0.0,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_job_id,
                    video_id=ctx["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="QUEUED",
                    progress_percent=0.0,
                    current_step=f"Queued subtitle burn-in ({export_id[:8]})",
                )
            )
            await session.commit()

        from backend.app.services.clip_generation.validator import ClipProbeResult

        async def _invalid_probe(**_kwargs):
            return ClipProbeResult(valid=False, error_message="Corrupt output dimensions")

        monkeypatch.setattr(burn_service, "validate_burned_export_output", _invalid_probe)

        await burn_service.execute_subtitle_burn_in(
            proc_job_id, export_id, ctx["clip_id"],
            str(ctx["clip_path"]), str(ctx["ass_path"]), str(final_path), str(temp_path), True,
        )

        assert not final_path.exists()
        assert not temp_path.exists()
        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert exp.status == "FAILED"
        assert "Corrupt output dimensions" in (exp.error_message or "")
        assert pjob.status == "FAILED"
    finally:
        monkeypatch.undo()
        await _teardown_clip(ctx, [final_path, temp_path])


@pytest.mark.asyncio
async def test_direct_promotion_failure_and_temp_cleanup_failure_recovery(audit_media, monkeypatch):
    """Non-EXDEV promotion PermissionError + locked temp cleanup leaves DB FAILED and recovers on reconcile."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    export_id = str(uuid.uuid4())
    proc_job_id = str(uuid.uuid4())
    final_path = settings.EXPORT_DIR / f"{export_id}.mp4"
    temp_path = settings.TEMP_DIR / f"{export_id}.tmp.mp4"

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ExportJob(
                    id=export_id,
                    clip_id=ctx["clip_id"],
                    video_id=ctx["video_id"],
                    output_filename="perm_fail.mp4",
                    output_path=f"storage/exports/{export_id}.mp4",
                    resolution="1080x1920",
                    fps=30.0,
                    encoder="libx264",
                    status="QUEUED",
                    progress_percent=0.0,
                )
            )
            session.add(
                ProcessingJob(
                    id=proc_job_id,
                    video_id=ctx["video_id"],
                    job_type=burn_service.JOB_TYPE_SUBTITLE_BURN_IN,
                    status="QUEUED",
                    progress_percent=0.0,
                    current_step=f"Queued subtitle burn-in ({export_id[:8]})",
                )
            )
            await session.commit()

        def _perm_replace(_src, _dst):
            raise PermissionError("Simulated OS permission lock on destination")

        def _failing_cleanup(_path):
            return False

        monkeypatch.setattr(burn_service.os, "replace", _perm_replace)
        monkeypatch.setattr(burn_service, "_cleanup_file", _failing_cleanup)

        await burn_service.execute_subtitle_burn_in(
            proc_job_id, export_id, ctx["clip_id"],
            str(ctx["clip_path"]), str(ctx["ass_path"]), str(final_path), str(temp_path), True,
        )

        # Even if temp cleanup fails due to file lock, DB must accurately mark FAILED
        assert not final_path.exists()
        assert temp_path.exists()
        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert exp.status == "FAILED"
        assert pjob.status == "FAILED"

        # Restore cleanup -> startup reconciliation purges leftover temp cleanly
        monkeypatch.undo()
        async with AsyncSessionLocal() as session:
            summary = await burn_service.reconcile_incomplete_exports(session)
        assert summary["purged_scratch"] >= 1
        assert not temp_path.exists()
    finally:
        monkeypatch.undo()
        await _teardown_clip(ctx, [final_path, temp_path])


@pytest.mark.asyncio
async def test_transient_commit_lock_retry_succeeds_and_cancel_after_complete_returns_409(
    audit_media,
    async_client: AsyncClient,
    monkeypatch,
):
    """Transient SQLite commit error retries succeed cleanly, and cancel after COMPLETED returns 409."""
    ctx = await _setup_clip(audit_media["aac_mp4"])
    from sqlalchemy.ext.asyncio import AsyncSession as SAAsyncSession

    orig_commit = SAAsyncSession.commit
    orig_promote = burn_service._atomic_promote_file
    armed = {"flag": False, "failures": 0}

    def _arm_after_promote(t: Path, f: Path) -> None:
        orig_promote(t, f)
        armed["flag"] = True

    async def _one_transient_commit_error(self):
        if armed["flag"] and armed["failures"] == 0:
            armed["failures"] += 1
            raise OSError("transient sqlite lock")
        return await orig_commit(self)

    monkeypatch.setattr(burn_service, "_atomic_promote_file", _arm_after_promote)
    monkeypatch.setattr(SAAsyncSession, "commit", _one_transient_commit_error)

    created_files: list[Path] = []
    try:
        res = await async_client.post(f"/api/v1/clips/{ctx['clip_id']}/export", json={"force_cpu": True})
        assert res.status_code == 202
        export_id = res.json()["export_id"]
        out_path = settings.EXPORT_DIR / f"{export_id}.mp4"
        created_files.append(out_path)

        final_data = None
        for _ in range(80):
            await asyncio.sleep(0.2)
            poll = await async_client.get(f"/api/v1/exports/{export_id}")
            final_data = poll.json()
            if final_data["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                break

        assert armed["failures"] == 1
        assert final_data["status"] == "COMPLETED"
        assert final_data["file_exists"] is True
        assert out_path.is_file()

        # Cancel AFTER COMPLETED -> 409 Conflict, status and file untouched
        c_res = await async_client.post(f"/api/v1/exports/{export_id}/cancel")
        assert c_res.status_code == 409
        check = await async_client.get(f"/api/v1/exports/{export_id}")
        assert check.json()["status"] == "COMPLETED"
        assert out_path.is_file()
    finally:
        monkeypatch.undo()
        await _teardown_clip(ctx, created_files)


@pytest.mark.asyncio
async def test_cancel_immediately_after_dequeue_and_on_ffmpeg_exit_zero(
    audit_media,
    async_client: AsyncClient,
    monkeypatch,
):
    """Verifies cancellation right after dequeue (before FFmpeg) and right as FFmpeg exits 0."""
    # Subcase A: Immediately after dequeue (before FFmpeg starts)
    ctx_a = await _setup_clip(audit_media["aac_mp4"])
    entered_probe = asyncio.Event()
    proceed_probe = asyncio.Event()
    orig_select = burn_service.select_burn_in_encoder
    select_calls = {"n": 0}

    async def _pause_worker_after_dequeue(*args, **kwargs):
        select_calls["n"] += 1
        # First call happens synchronously in create_and_enqueue_burn_in_job; second is in worker right after dequeue
        if select_calls["n"] >= 2:
            entered_probe.set()
            await proceed_probe.wait()
        return await orig_select(*args, **kwargs)

    monkeypatch.setattr(burn_service, "select_burn_in_encoder", _pause_worker_after_dequeue)
    try:
        r_a = await async_client.post(f"/api/v1/clips/{ctx_a['clip_id']}/export", json={"force_cpu": True})
        assert r_a.status_code == 202
        exp_a = r_a.json()["export_id"]
        job_a = r_a.json()["job_id"]

        await asyncio.wait_for(entered_probe.wait(), timeout=10.0)
        cancel_a = await async_client.post(f"/api/v1/exports/{exp_a}/cancel")
        assert cancel_a.status_code == 200
        assert cancel_a.json()["status"] == "CANCELLED"
        proceed_probe.set()
        await asyncio.sleep(0.25)

        async with AsyncSessionLocal() as session:
            ea = await session.get(ExportJob, exp_a)
            ja = await session.get(ProcessingJob, job_a)
        assert ea.status == "CANCELLED"
        assert ja.status == "CANCELLED"
        assert not (settings.EXPORT_DIR / f"{exp_a}.mp4").exists()
    finally:
        proceed_probe.set()
        monkeypatch.undo()
        await _teardown_clip(ctx_a)

    # Subcase B: Right when FFmpeg finishes (exit 0) -> cancel arrives before output validation
    ctx_b = await _setup_clip(audit_media["aac_mp4"])
    orig_validate_out = burn_service.validate_burned_export_output
    hit_post_ffmpeg = asyncio.Event()
    release_post_ffmpeg = asyncio.Event()

    async def _intercept_just_after_exit(*args, **kwargs):
        hit_post_ffmpeg.set()
        await release_post_ffmpeg.wait()
        return await orig_validate_out(*args, **kwargs)

    monkeypatch.setattr(burn_service, "validate_burned_export_output", _intercept_just_after_exit)
    created_b: list[Path] = []
    try:
        r_b = await async_client.post(f"/api/v1/clips/{ctx_b['clip_id']}/export", json={"force_cpu": True})
        exp_b = r_b.json()["export_id"]
        job_b = r_b.json()["job_id"]
        created_b.extend([settings.EXPORT_DIR / f"{exp_b}.mp4", settings.TEMP_DIR / f"{exp_b}.tmp.mp4"])

        await asyncio.wait_for(hit_post_ffmpeg.wait(), timeout=20.0)
        cancel_b = await async_client.post(f"/api/v1/jobs/{job_b}/cancel")
        assert cancel_b.status_code == 200
        assert cancel_b.json()["status"] == "CANCELLED"
        release_post_ffmpeg.set()
        await asyncio.sleep(0.3)

        async with AsyncSessionLocal() as session:
            eb = await session.get(ExportJob, exp_b)
            jb = await session.get(ProcessingJob, job_b)
        assert eb.status == "CANCELLED"
        assert jb.status == "CANCELLED"
        assert not (settings.EXPORT_DIR / f"{exp_b}.mp4").exists()
        assert not (settings.TEMP_DIR / f"{exp_b}.tmp.mp4").exists()
    finally:
        release_post_ffmpeg.set()
        monkeypatch.undo()
        await _teardown_clip(ctx_b, created_b)

