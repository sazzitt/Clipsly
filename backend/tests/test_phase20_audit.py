"""Phase 20 Final QA: Restart Recovery, Security Containment, DB Integrity & AI Fallbacks."""

import asyncio
import subprocess
import uuid
from pathlib import Path

from httpx import AsyncClient
import pytest
from sqlalchemy import delete, event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.models.audio_asset import AudioAsset
from backend.app.models.base import Base
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.transcript import Transcript
from backend.app.models.video import Video
from backend.app.services.highlight_detection.detector import detect_highlights_pipeline
from backend.app.services.queue import reconcile_interrupted_startup_state
from backend.app.services.subtitles.ass_storage import (
    atomic_write_ass_file,
    delete_ass_file,
    get_ass_file_path,
    validate_clip_id,
)
from backend.app.services.subtitles.burn_service import reconcile_incomplete_exports


@pytest.fixture(scope="module")
def phase20_valid_mp4(tmp_path_factory) -> Path:
    """Creates a minimal valid 5.5s 1080x1920 H.264/AAC MP4 for disposable recovery tests."""
    media_dir = tmp_path_factory.mktemp("phase20_recovery_media")
    out_mp4 = media_dir / "valid_5s.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=5.5:size=1080x1920:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=5.5",
            "-ac",
            "2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(out_mp4),
        ],
        check=True,
    )
    return out_mp4


@pytest.mark.asyncio
async def test_phase20_restart_recovery_four_scenarios(tmp_path, monkeypatch, phase20_valid_mp4):
    """Tests startup recovery on a disposable SQLite DB & storage directory across all 4 crash scenarios:
    1. Job QUEUED/PENDING at restart.
    2. Job PROCESSING at restart (AudioAsset, Clip re-render preserving valid prior MP4, scratch files).
    3. Incomplete ExportJob (pre-promotion scratch vs post-promotion valid MP4 recovery).
    4. Pre-existing FAILED and COMPLETED operations remain preserved untouched.
    """
    temp_storage = tmp_path / "storage"
    for sub in ("uploads", "audio", "clips", "exports", "subtitles", "temp", "cache"):
        (temp_storage / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "STORAGE_DIR", temp_storage)

    disp_db = tmp_path / "disposable_restart.db"
    disp_engine = create_async_engine(f"sqlite+aiosqlite:///{disp_db}", echo=False)

    @event.listens_for(disp_engine.sync_engine, "connect")
    def _pragmas(dbapi_conn, _rec):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.close()

    async with disp_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    SessionMaker = async_sessionmaker(bind=disp_engine, class_=AsyncSession, expire_on_commit=False)

    vid_id = str(uuid.uuid4())
    valid_source = temp_storage / "uploads" / f"{vid_id}.mp4"
    valid_source.write_bytes(phase20_valid_mp4.read_bytes())

    clip_queued_id = str(uuid.uuid4())
    clip_rerender_id = str(uuid.uuid4())
    clip_completed_id = str(uuid.uuid4())

    prior_rerender_mp4 = temp_storage / "clips" / f"{clip_rerender_id}.mp4"
    prior_rerender_mp4.write_bytes(phase20_valid_mp4.read_bytes())
    valid_completed_mp4 = temp_storage / "clips" / f"{clip_completed_id}.mp4"
    valid_completed_mp4.write_bytes(phase20_valid_mp4.read_bytes())

    exp_pre_id = str(uuid.uuid4())
    exp_post_id = str(uuid.uuid4())
    exp_prev_failed_id = str(uuid.uuid4())
    exp_post_mp4 = temp_storage / "exports" / f"{exp_post_id}.mp4"
    exp_post_mp4.write_bytes(phase20_valid_mp4.read_bytes())

    # Scratch files left behind by interrupted operations
    orphan_tmp_upload = temp_storage / "temp" / "upload_aborted.tmp"
    orphan_tmp_wav = temp_storage / "temp" / "temp_aborted.wav"
    orphan_tmp_mp4 = temp_storage / "temp" / f"{clip_rerender_id}.tmp.mp4"
    orphan_exp_staging = temp_storage / "exports" / f"{exp_pre_id}.staging.mp4"
    for f in (orphan_tmp_upload, orphan_tmp_wav, orphan_tmp_mp4, orphan_exp_staging):
        f.write_bytes(b"SCRATCH_BYTES")

    job_queued_id = str(uuid.uuid4())
    job_pending_hl_id = str(uuid.uuid4())
    job_proc_audio_id = str(uuid.uuid4())
    job_proc_clip_id = str(uuid.uuid4())
    job_burn_pre_id = str(uuid.uuid4())
    job_burn_post_id = str(uuid.uuid4())
    job_prev_failed_id = str(uuid.uuid4())
    audio_proc_id = str(uuid.uuid4())

    try:
        async with SessionMaker() as session:
            session.add(
                Video(
                    id=vid_id,
                    filename=valid_source.name,
                    original_filename="restart_source.mp4",
                    file_path=f"storage/uploads/{valid_source.name}",
                    file_size_bytes=valid_source.stat().st_size,
                    duration_seconds=5.5,
                    width=1080,
                    height=1920,
                    aspect_ratio="9:16",
                    fps=30.0,
                    video_codec="h264",
                    audio_codec="aac",
                    audio_sample_rate=48000,
                    audio_channels=2,
                    status="READY",
                )
            )
            session.add(
                AudioAsset(
                    id=audio_proc_id,
                    video_id=vid_id,
                    job_id=job_proc_audio_id,
                    filename="in_flight.wav",
                    file_path=str(temp_storage / "audio" / "in_flight.wav"),
                    file_size_bytes=1024,
                    duration_seconds=5.5,
                    format="wav",
                    codec="pcm_s16le",
                    sample_rate=16000,
                    channels=1,
                    channel_layout="mono",
                    bit_depth=16,
                    source_stream_index=1,
                    status="PROCESSING",
                )
            )
            session.add_all(
                [
                    Clip(
                        id=clip_queued_id,
                        video_id=vid_id,
                        title="Initial Queued Clip",
                        start_ms=0,
                        end_ms=5000,
                        duration_ms=5000,
                        conversion_mode="BLUR_PAD",
                        aspect_ratio_mode="BLUR_PAD",
                        status="QUEUED",
                    ),
                    Clip(
                        id=clip_rerender_id,
                        video_id=vid_id,
                        title="Re-rendering Clip With Prior MP4",
                        start_ms=500,
                        end_ms=5500,
                        duration_ms=5000,
                        conversion_mode="CROP_CENTER",
                        aspect_ratio_mode="CROP_CENTER",
                        rendered_start_ms=0,
                        rendered_end_ms=5500,
                        rendered_conversion_mode="BLUR_PAD",
                        output_path=f"storage/clips/{clip_rerender_id}.mp4",
                        output_filename=f"{clip_rerender_id}.mp4",
                        file_size_bytes=prior_rerender_mp4.stat().st_size,
                        status="PROCESSING",
                    ),
                    Clip(
                        id=clip_completed_id,
                        video_id=vid_id,
                        title="Healthy Completed Clip",
                        start_ms=0,
                        end_ms=5500,
                        duration_ms=5500,
                        conversion_mode="BLUR_PAD",
                        aspect_ratio_mode="BLUR_PAD",
                        rendered_start_ms=0,
                        rendered_end_ms=5500,
                        rendered_conversion_mode="BLUR_PAD",
                        output_path=f"storage/clips/{clip_completed_id}.mp4",
                        output_filename=f"{clip_completed_id}.mp4",
                        file_size_bytes=valid_completed_mp4.stat().st_size,
                        width=1080,
                        height=1920,
                        audio_codec="aac",
                        status="COMPLETED",
                    ),
                ]
            )
            session.add_all(
                [
                    ExportJob(
                        id=exp_pre_id,
                        clip_id=clip_completed_id,
                        video_id=vid_id,
                        output_filename=f"{exp_pre_id}.mp4",
                        output_path=f"storage/exports/{exp_pre_id}.mp4",
                        resolution="1080x1920",
                        fps=30.0,
                        encoder="libx264",
                        status="RENDERING",
                    ),
                    ExportJob(
                        id=exp_post_id,
                        clip_id=clip_completed_id,
                        video_id=vid_id,
                        output_filename=f"{exp_post_id}.mp4",
                        output_path=f"storage/exports/{exp_post_id}.mp4",
                        resolution="1080x1920",
                        fps=30.0,
                        encoder="libx264",
                        status="RENDERING",
                    ),
                    ExportJob(
                        id=exp_prev_failed_id,
                        clip_id=clip_completed_id,
                        video_id=vid_id,
                        output_filename=f"{exp_prev_failed_id}.mp4",
                        output_path=f"storage/exports/{exp_prev_failed_id}.mp4",
                        resolution="1080x1920",
                        fps=30.0,
                        encoder="libx264",
                        status="FAILED",
                        error_message="Prior manual failure message.",
                    ),
                ]
            )
            session.add_all(
                [
                    ProcessingJob(
                        id=job_queued_id,
                        video_id=vid_id,
                        job_type="CLIP_GENERATION",
                        status="QUEUED",
                        progress_percent=0.0,
                        current_step="Queued",
                    ),
                    ProcessingJob(
                        id=job_pending_hl_id,
                        video_id=vid_id,
                        job_type="HIGHLIGHT_DETECTION",
                        status="PENDING",
                        progress_percent=0.0,
                        current_step="Pending",
                    ),
                    ProcessingJob(
                        id=job_proc_audio_id,
                        video_id=vid_id,
                        job_type="AUDIO_EXTRACTION",
                        status="PROCESSING",
                        progress_percent=40.0,
                        current_step="Extracting",
                    ),
                    ProcessingJob(
                        id=job_proc_clip_id,
                        video_id=vid_id,
                        job_type="CLIP_GENERATION",
                        status="PROCESSING",
                        progress_percent=65.0,
                        current_step="Rendering",
                    ),
                    ProcessingJob(
                        id=job_burn_pre_id,
                        video_id=vid_id,
                        job_type="SUBTITLE_BURN_IN",
                        status="PROCESSING",
                        progress_percent=30.0,
                        current_step=f"Burning subtitles ({exp_pre_id[:8]})",
                    ),
                    ProcessingJob(
                        id=job_burn_post_id,
                        video_id=vid_id,
                        job_type="SUBTITLE_BURN_IN",
                        status="PROCESSING",
                        progress_percent=99.0,
                        current_step=f"Burning subtitles ({exp_post_id[:8]})",
                    ),
                    ProcessingJob(
                        id=job_prev_failed_id,
                        video_id=vid_id,
                        job_type="TRANSCRIPTION",
                        status="FAILED",
                        progress_percent=12.0,
                        current_step="Failed",
                        error_message="Previous transcription failure preserved.",
                    ),
                ]
            )
            await session.commit()

        # Execute exact startup recovery sequence
        async with SessionMaker() as recovery_session:
            exp_summary = await reconcile_incomplete_exports(recovery_session)
            q_summary = await reconcile_interrupted_startup_state(recovery_session)

        assert exp_summary["recovered_completed"] == 1
        assert exp_summary["marked_failed"] == 1
        assert q_summary["purged_temp_files"] >= 2
        assert q_summary["interrupted_jobs"] == 4
        assert q_summary["recovered_audio_assets"] == 1
        assert q_summary["recovered_clips"] == 2

        # Scratch files removed; valid media files NEVER deleted
        assert not orphan_tmp_upload.exists()
        assert not orphan_tmp_wav.exists()
        assert not orphan_tmp_mp4.exists()
        assert not orphan_exp_staging.exists()
        assert valid_source.exists()
        assert prior_rerender_mp4.exists() and prior_rerender_mp4.stat().st_size > 0
        assert valid_completed_mp4.exists()
        assert exp_post_mp4.exists()

        # Assert exact recovered DB states
        async with SessionMaker() as check_session:
            for j_id in (job_queued_id, job_pending_hl_id, job_proc_audio_id, job_proc_clip_id, job_burn_pre_id):
                j = await check_session.get(ProcessingJob, j_id)
                assert j.status == "INTERRUPTED"
            j_burn_ok = await check_session.get(ProcessingJob, job_burn_post_id)
            assert j_burn_ok.status == "COMPLETED"
            j_prev_fail = await check_session.get(ProcessingJob, job_prev_failed_id)
            assert j_prev_fail.status == "FAILED"
            assert j_prev_fail.error_message == "Previous transcription failure preserved."

            c_queued = await check_session.get(Clip, clip_queued_id)
            assert c_queued.status == "FAILED"
            assert c_queued.output_path is None

            c_rerender = await check_session.get(Clip, clip_rerender_id)
            assert c_rerender.status == "FAILED"
            assert c_rerender.output_path == f"storage/clips/{clip_rerender_id}.mp4"
            assert c_rerender.rendered_start_ms == 0
            assert c_rerender.rendered_conversion_mode == "BLUR_PAD"

            c_done = await check_session.get(Clip, clip_completed_id)
            assert c_done.status == "COMPLETED"

            a_proc = await check_session.get(AudioAsset, audio_proc_id)
            assert a_proc.status == "FAILED"

            e_pre = await check_session.get(ExportJob, exp_pre_id)
            assert e_pre.status == "FAILED"
            e_post = await check_session.get(ExportJob, exp_post_id)
            assert e_post.status == "COMPLETED"
            e_prev = await check_session.get(ExportJob, exp_prev_failed_id)
            assert e_prev.status == "FAILED"
            assert e_prev.error_message == "Prior manual failure message."
    finally:
        await disp_engine.dispose()


@pytest.mark.asyncio
async def test_phase20_security_and_path_containment(async_client: AsyncClient, tmp_path):
    """Verifies Host filtering, delete_clip path containment, download filename sanitization, and host-path privacy."""
    # 1. External Host header blocked with 403
    evil_res = await async_client.get(
        "/api/v1/system/health",
        headers={"host": "evil.attacker.example"},
    )
    assert evil_res.status_code == 403
    assert evil_res.json()["error_code"] == "FORBIDDEN_HOST"

    # 2. Traversal IDs rejected by ASS storage validator
    with pytest.raises(ValueError):
        validate_clip_id("../../etc/passwd")
    with pytest.raises(ValueError):
        get_ass_file_path("clip/..\\escape")

    # 3. Path containment in delete_clip + privacy in _serialize_clip & _serialize_subtitle_track + safe download filename
    vid_id = str(uuid.uuid4())
    clip_external_id = str(uuid.uuid4())
    clip_internal_id = str(uuid.uuid4())
    outside_protected = tmp_path / "do_not_delete_outside.txt"
    outside_protected.write_text("KEEP_ME_SAFE", encoding="utf-8")

    internal_mp4 = settings.CLIPS_DIR / f"{clip_internal_id}.mp4"
    internal_mp4.write_bytes(b"FAKE_VALID_CLIP_BYTES")
    ass_path = atomic_write_ass_file(clip_internal_id, "[Script Info]\nTitle: T\n")

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                Video(
                    id=vid_id,
                    filename=f"{vid_id}.mp4",
                    original_filename="sec_source.mp4",
                    file_path=f"storage/uploads/{vid_id}.mp4",
                    file_size_bytes=1024,
                    duration_seconds=12.0,
                    width=1280,
                    height=720,
                    aspect_ratio="16:9",
                    fps=30.0,
                    video_codec="h264",
                    audio_codec="aac",
                    audio_sample_rate=48000,
                    audio_channels=2,
                    status="READY",
                )
            )
            session.add(
                Clip(
                    id=clip_external_id,
                    video_id=vid_id,
                    title="External Path Clip",
                    start_ms=0,
                    end_ms=5000,
                    duration_ms=5000,
                    status="COMPLETED",
                    output_path=str(outside_protected),
                    error_message=f"Simulated error in {settings.STORAGE_DIR}\\temp\\oops.mp4",
                )
            )
            session.add(
                Clip(
                    id=clip_internal_id,
                    video_id=vid_id,
                    title="../../bad*title<>?.mp4",
                    start_ms=0,
                    end_ms=5000,
                    duration_ms=5000,
                    status="COMPLETED",
                    output_path=str(internal_mp4),
                    output_filename=None,
                )
            )
            session.add(
                SubtitleTrack(
                    id=str(uuid.uuid4()),
                    clip_id=clip_internal_id,
                    preset_name="KARAOKE_AMBER",
                    ass_file_path=str(ass_path),
                    compile_status="COMPILED",
                    is_active=True,
                )
            )
            await session.commit()

        # _serialize_clip redacts raw host directory prefixes
        get_ext = await async_client.get(f"/api/v1/clips/{clip_external_id}")
        assert get_ext.status_code == 200
        ext_json = get_ext.json()
        assert ext_json["output_path"] == outside_protected.name
        assert str(settings.STORAGE_DIR.parent) not in (ext_json["error_message"] or "")
        assert "<workspace>" in (ext_json["error_message"] or "")

        get_int = await async_client.get(f"/api/v1/clips/{clip_internal_id}")
        assert get_int.status_code == 200
        assert get_int.json()["output_path"] == f"storage/clips/{clip_internal_id}.mp4"

        sub_resp = await async_client.get(f"/api/v1/clips/{clip_internal_id}/subtitles")
        assert sub_resp.status_code == 200
        assert sub_resp.json()["ass_file_path"] == f"storage/subtitles/{clip_internal_id}.ass"

        # Download Content-Disposition uses sanitized filename without directory separators
        dl_resp = await async_client.get(f"/api/v1/clips/{clip_internal_id}/download")
        assert dl_resp.status_code == 200
        disp = dl_resp.headers.get("content-disposition", "")
        assert "/" not in disp and "\\" not in disp and ".." not in disp

        # DELETE external clip must NOT unlink protected file outside STORAGE_DIR
        del_ext = await async_client.delete(f"/api/v1/clips/{clip_external_id}")
        assert del_ext.status_code == 200
        assert outside_protected.exists()
        assert outside_protected.read_text(encoding="utf-8") == "KEEP_ME_SAFE"

        # DELETE internal clip cleans up internal MP4 + compiled ASS file
        del_int = await async_client.delete(f"/api/v1/clips/{clip_internal_id}")
        assert del_int.status_code == 200
        assert not internal_mp4.exists()
        assert not ass_path.exists()
    finally:
        delete_ass_file(clip_internal_id)
        internal_mp4.unlink(missing_ok=True)
        async with AsyncSessionLocal() as session:
            await session.execute(delete(Video).where(Video.id == vid_id))
            await session.commit()


@pytest.mark.asyncio
async def test_phase20_database_pragmas_and_empty_transcript_highlights():
    """Verifies WAL mode, PRAGMA foreign_keys=ON per session, and empty-transcript highlight handling."""
    vid_id = str(uuid.uuid4())
    tr_id = str(uuid.uuid4())
    try:
        async with AsyncSessionLocal() as session:
            fk = (await session.execute(text("PRAGMA foreign_keys;"))).scalar_one()
            jm = (await session.execute(text("PRAGMA journal_mode;"))).scalar_one()
            assert fk == 1
            assert str(jm).lower() == "wal"

            session.add(
                Video(
                    id=vid_id,
                    filename=f"{vid_id}.mp4",
                    original_filename="silent_source.mp4",
                    file_path=f"storage/uploads/{vid_id}.mp4",
                    file_size_bytes=512,
                    duration_seconds=320.0,
                    width=1280,
                    height=720,
                    aspect_ratio="16:9",
                    fps=30.0,
                    video_codec="h264",
                    audio_codec="aac",
                    audio_sample_rate=48000,
                    audio_channels=2,
                    status="READY",
                )
            )
            session.add(
                Transcript(
                    id=tr_id,
                    video_id=vid_id,
                    model_name="base",
                    compute_type="int8",
                    device="cpu",
                    language="en",
                    status="COMPLETED",
                    full_text="   ",
                    word_count=0,
                    segment_count=0,
                    audio_duration_seconds=320.0,
                    is_active=True,
                )
            )
            await session.commit()

            highlights = await detect_highlights_pipeline(video_id=vid_id, db=session)
            assert highlights == []
    finally:
        async with AsyncSessionLocal() as session:
            await session.execute(delete(Video).where(Video.id == vid_id))
            await session.commit()
