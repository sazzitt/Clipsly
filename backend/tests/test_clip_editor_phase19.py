"""Backend unit and real-FFmpeg integration tests for Phase 19 Clip Editor, Preview & Export."""

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy import delete, select

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.video import Video
from backend.app.services.subtitles.ass_generator import generate_ass_document
from backend.app.services.subtitles.ass_storage import atomic_write_ass_file, delete_ass_file
from backend.app.services.subtitles.burn_service import validate_burned_export_output


@pytest.fixture(scope="session")
def phase19_source_media(tmp_path_factory):
    """Generates a real 12.0s 1280x720 MP4 with AAC audio for Phase 19 editor tests."""
    media_dir = tmp_path_factory.mktemp("phase19_editor_media")
    src_mp4 = media_dir / "source_12s.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=12.0:size=1280x720:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=520:sample_rate=48000:duration=12.0",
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
            str(src_mp4),
        ],
        check=True,
    )
    return src_mp4


async def _cleanup_video_and_assets(video_id: str, clip_ids: list[str], src_path: Path | None = None) -> None:
    async with AsyncSessionLocal() as session:
        exps = (
            await session.execute(select(ExportJob).where(ExportJob.video_id == video_id))
        ).scalars().all()
        for exp in exps:
            p = settings.EXPORT_DIR / f"{exp.id}.mp4"
            if p.exists():
                p.unlink(missing_ok=True)
        await session.execute(delete(ExportJob).where(ExportJob.video_id == video_id))
        await session.execute(delete(ProcessingJob).where(ProcessingJob.video_id == video_id))
        for cid in clip_ids:
            delete_ass_file(cid)
            clip_file = settings.CLIPS_DIR / f"{cid}.mp4"
            if clip_file.exists():
                clip_file.unlink(missing_ok=True)
        await session.execute(delete(Video).where(Video.id == video_id))
        await session.commit()
    if src_path and src_path.exists():
        src_path.unlink(missing_ok=True)


async def _seed_video(video_id: str, src_path: Path, duration_seconds: float = 12.0) -> None:
    async with AsyncSessionLocal() as session:
        video = Video(
            id=video_id,
            filename=src_path.name,
            original_filename="phase19_source.mp4",
            file_path=str(src_path),
            file_size_bytes=src_path.stat().st_size if src_path.exists() else 1024000,
            duration_seconds=duration_seconds,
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
        session.add(video)
        await session.commit()


@pytest.mark.asyncio
async def test_clip_get_and_patch_validation_boundaries(tmp_path, async_client: AsyncClient):
    """Verifies GET returns source bounds and PATCH enforces timing, title, and framing validation."""
    v_id = str(uuid.uuid4())
    fake_src = tmp_path / f"{v_id}.mp4"
    fake_src.write_bytes(b"placeholder")
    await _seed_video(v_id, fake_src, duration_seconds=12.0)

    clip_id = None
    try:
        create_res = await async_client.post(
            "/api/v1/clips",
            json={
                "video_id": v_id,
                "title": "Boundary Check Clip",
                "start_ms": 1000,
                "end_ms": 7000,
                "aspect_ratio_mode": "BLUR_PAD",
            },
        )
        assert create_res.status_code == 201
        created = create_res.json()
        clip_id = created["id"]

        assert created["video_duration_ms"] == 12000
        assert created["source_width"] == 1280
        assert created["source_height"] == 720
        assert created["source_fps"] == 30.0
        assert created["source_has_audio"] is True
        assert created["media_needs_rerender"] is False

        # GET /clips/{id} carries full editor context
        get_res = await async_client.get(f"/api/v1/clips/{clip_id}")
        assert get_res.status_code == 200
        assert get_res.json()["video_duration_ms"] == 12000

        # Invalid blank title
        res_blank = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={"title": "   "},
        )
        assert res_blank.status_code == 422

        # Reversed timestamps (end <= start)
        res_rev = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={"start_ms": 6000, "end_ms": 5000},
        )
        assert res_rev.status_code == 422

        # Below minimum 5000ms clip duration
        res_short = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={"start_ms": 2000, "end_ms": 5500},
        )
        assert res_short.status_code == 422

        # Exceeds source video duration (12000 ms)
        res_overflow = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={"start_ms": 2000, "end_ms": 13500},
        )
        assert res_overflow.status_code == 422
        assert "exceeds source video duration" in res_overflow.json()["detail"]

        # Unsupported framing mode rejected cleanly
        res_mode = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={"conversion_mode": "UNKNOWN_PAN_3D"},
        )
        assert res_mode.status_code == 422

        # Valid update persists across reload
        res_ok = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={
                "title": "Edited Boundary Clip",
                "start_ms": 2500,
                "end_ms": 11500,
                "conversion_mode": "FIT_LETTERBOX",
            },
        )
        assert res_ok.status_code == 200
        body = res_ok.json()
        assert body["title"] == "Edited Boundary Clip"
        assert body["start_ms"] == 2500
        assert body["end_ms"] == 11500
        assert body["duration_ms"] == 9000
        assert body["conversion_mode"] == "FIT_LETTERBOX"
        assert body["aspect_ratio_mode"] == "FIT_LETTERBOX"

        # GET verifies persistence
        reload_res = await async_client.get(f"/api/v1/clips/{clip_id}")
        assert reload_res.status_code == 200
        assert reload_res.json()["start_ms"] == 2500
        assert reload_res.json()["end_ms"] == 11500
        assert reload_res.json()["conversion_mode"] == "FIT_LETTERBOX"
    finally:
        await _cleanup_video_and_assets(v_id, [clip_id] if clip_id else [], fake_src)


@pytest.mark.asyncio
async def test_phase19_inplace_rerender_sync_and_burn_export_workflow(
    phase19_source_media,
    tmp_path,
    async_client: AsyncClient,
):
    """End-to-end test: Generate clip -> edit bounds & framing -> block stale burn -> in-place render -> burn export."""
    v_id = str(uuid.uuid4())
    src = tmp_path / f"{v_id}.mp4"
    shutil.copy(phase19_source_media, src)
    await _seed_video(v_id, src, duration_seconds=12.0)

    clip_id = None
    try:
        # 1. Generate initial 5.5s BLUR_PAD clip (0ms .. 5500ms)
        gen_res = await async_client.post(
            "/api/v1/clips/generate",
            json={
                "video_id": v_id,
                "title": "Original Phase 19 Clip",
                "start_ms": 0,
                "end_ms": 5500,
                "conversion_mode": "BLUR_PAD",
                "force_cpu": True,
            },
        )
        assert gen_res.status_code == 202
        clip_id = gen_res.json()["clip_id"]
        job_id = gen_res.json()["job_id"]

        for _ in range(60):
            await asyncio.sleep(0.3)
            j_res = await async_client.get(f"/api/v1/jobs/{job_id}")
            if j_res.json()["status"] in ("COMPLETED", "FAILED"):
                break

        c_res = await async_client.get(f"/api/v1/clips/{clip_id}")
        assert c_res.status_code == 200
        c_data = c_res.json()
        assert c_data["status"] == "COMPLETED"
        assert c_data["media_needs_rerender"] is False
        assert c_data["rendered_start_ms"] == 0
        assert c_data["rendered_end_ms"] == 5500
        assert c_data["rendered_conversion_mode"] == "BLUR_PAD"

        # Seed active compiled subtitle track
        async with AsyncSessionLocal() as session:
            track_id = str(uuid.uuid4())
            track = SubtitleTrack(
                id=track_id,
                clip_id=clip_id,
                preset_name="MINIMAL",
                is_enabled=True,
                is_active=True,
                language="en",
                compile_status="COMPILED",
            )
            ev = SubtitleEvent(
                id=str(uuid.uuid4()),
                track_id=track_id,
                sequence_index=0,
                start_ms=400,
                end_ms=4500,
                text="Phase 19 test caption",
                words_json=json.dumps([
                    {"text": "Phase", "start_ms": 400, "end_ms": 1400},
                    {"text": "19", "start_ms": 1400, "end_ms": 2200},
                    {"text": "test", "start_ms": 2200, "end_ms": 3300},
                    {"text": "caption", "start_ms": 3300, "end_ms": 4500},
                ]),
                style_name="Default",
            )
            track.events = [ev]
            session.add(track)
            session.add(ev)
            ass_content = generate_ass_document(track)
            ass_path = atomic_write_ass_file(clip_id, ass_content)
            track.ass_file_path = str(ass_path)
            await session.commit()

        # 2. Title-only PATCH does NOT invalidate rendered media
        title_patch = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={"title": "Renamed Phase 19 Clip"},
        )
        assert title_patch.status_code == 200
        assert title_patch.json()["media_needs_rerender"] is False

        # 3. Structural PATCH (timestamps + framing) flags media_needs_rerender and blocks burn-in
        struct_patch = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={
                "start_ms": 2000,
                "end_ms": 8500,
                "conversion_mode": "CROP_CENTER",
            },
        )
        assert struct_patch.status_code == 200
        patched = struct_patch.json()
        assert patched["media_needs_rerender"] is True
        assert patched["rendered_start_ms"] == 0
        assert patched["rendered_end_ms"] == 5500
        assert patched["rendered_conversion_mode"] == "BLUR_PAD"

        # Attempting burn-in before re-rendering clip fails with 409 Conflict
        stale_export_res = await async_client.post(
            f"/api/v1/clips/{clip_id}/export",
            json={"force_cpu": True},
        )
        assert stale_export_res.status_code == 409
        assert "Re-render the 9:16 clip" in stale_export_res.json()["detail"]

        # 4. In-place re-render via POST /clips/{id}/render updates the SAME clip_id
        rerender_res = await async_client.post(
            f"/api/v1/clips/{clip_id}/render",
            json={
                "title": "Re-Rendered Crop Clip",
                "start_ms": 2000,
                "end_ms": 8500,
                "conversion_mode": "CROP_CENTER",
                "force_cpu": True,
            },
        )
        assert rerender_res.status_code == 202
        assert rerender_res.json()["clip_id"] == clip_id
        rerender_job_id = rerender_res.json()["job_id"]

        for _ in range(60):
            await asyncio.sleep(0.3)
            j_res = await async_client.get(f"/api/v1/jobs/{rerender_job_id}")
            if j_res.json()["status"] in ("COMPLETED", "FAILED"):
                break

        # Verify no duplicate clip created for video
        list_res = await async_client.get("/api/v1/clips", params={"video_id": v_id})
        assert list_res.status_code == 200
        assert list_res.json()["total"] == 1

        after_render = (await async_client.get(f"/api/v1/clips/{clip_id}")).json()
        assert after_render["status"] == "COMPLETED"
        assert after_render["title"] == "Re-Rendered Crop Clip"
        assert after_render["duration_ms"] == 6500
        assert after_render["conversion_mode"] == "CROP_CENTER"
        assert after_render["rendered_start_ms"] == 2000
        assert after_render["rendered_end_ms"] == 8500
        assert after_render["rendered_conversion_mode"] == "CROP_CENTER"
        assert after_render["media_needs_rerender"] is False

        # 5. Burn-in export succeeds cleanly after re-render
        export_res = await async_client.post(
            f"/api/v1/clips/{clip_id}/export",
            json={"force_cpu": True},
        )
        assert export_res.status_code == 202
        export_id = export_res.json()["export_id"]

        # Conflict check while active export runs or queued
        conflict_patch = await async_client.patch(
            f"/api/v1/clips/{clip_id}",
            json={"start_ms": 1000, "end_ms": 7000},
        )
        # Either finishes very fast or raises 409 if still active
        assert conflict_patch.status_code in (200, 409)

        final_exp = None
        for _ in range(80):
            await asyncio.sleep(0.3)
            e_res = await async_client.get(f"/api/v1/exports/{export_id}")
            final_exp = e_res.json()
            if final_exp["status"] in ("COMPLETED", "FAILED"):
                break

        assert final_exp is not None
        assert final_exp["status"] == "COMPLETED", f"Export failed: {final_exp}"
        assert final_exp["encoder"] == "libx264"
        assert final_exp["file_exists"] is True

        export_disk = settings.EXPORT_DIR / f"{export_id}.mp4"
        probe = await validate_burned_export_output(
            file_path=export_disk,
            expected_duration_seconds=6.5,
            expected_width=1080,
            expected_height=1920,
            expect_audio=True,
            duration_tolerance_seconds=0.5,
        )
        assert probe.valid, probe.error_message

        # Stream & Download endpoints work for final rendered preview
        stream_res = await async_client.get(
            f"/api/v1/exports/{export_id}/stream",
            headers={"Range": "bytes=0-1023"},
        )
        assert stream_res.status_code == 206
        assert len(stream_res.content) == 1024

        dl_res = await async_client.get(f"/api/v1/exports/{export_id}/download")
        assert dl_res.status_code == 200
        assert "attachment" in dl_res.headers.get("content-disposition", "")

        # Source file untouched
        assert src.exists()
    finally:
        await _cleanup_video_and_assets(v_id, [clip_id] if clip_id else [], src)


@pytest.mark.asyncio
async def test_phase19_render_validation_and_cancellation(
    phase19_source_media,
    tmp_path,
    async_client: AsyncClient,
):
    """Verifies POST /clips/{id}/render error contracts (404, 422) and clean cancellation."""
    missing_res = await async_client.post(f"/api/v1/clips/{uuid.uuid4()}/render", json={})
    assert missing_res.status_code == 404

    v_id = str(uuid.uuid4())
    src = tmp_path / f"{v_id}.mp4"
    shutil.copy(phase19_source_media, src)
    await _seed_video(v_id, src, duration_seconds=12.0)

    clip_id = None
    try:
        draft_res = await async_client.post(
            "/api/v1/clips",
            json={
                "video_id": v_id,
                "title": "Render Validation Draft",
                "start_ms": 1000,
                "end_ms": 7000,
                "aspect_ratio_mode": "BLUR_PAD",
            },
        )
        assert draft_res.status_code == 201
        clip_id = draft_res.json()["id"]

        # Overflow source duration
        bad_overflow = await async_client.post(
            f"/api/v1/clips/{clip_id}/render",
            json={"start_ms": 1000, "end_ms": 15000, "force_cpu": True},
        )
        assert bad_overflow.status_code == 422

        # Invalid conversion mode
        bad_mode = await async_client.post(
            f"/api/v1/clips/{clip_id}/render",
            json={"conversion_mode": "3D_HOLOGRAM", "force_cpu": True},
        )
        assert bad_mode.status_code == 422

        # Queue valid render and cancel immediately
        ok_render = await async_client.post(
            f"/api/v1/clips/{clip_id}/render",
            json={"conversion_mode": "FIT_LETTERBOX", "force_cpu": True},
        )
        assert ok_render.status_code == 202
        assert ok_render.json()["status"] == "QUEUED"

        cancel_res = await async_client.post(f"/api/v1/clips/{clip_id}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["status"] == "CANCELLED"

        after_cancel = await async_client.get(f"/api/v1/clips/{clip_id}")
        assert after_cancel.status_code == 200
        assert after_cancel.json()["status"] == "CANCELLED"
    finally:
        await _cleanup_video_and_assets(v_id, [clip_id] if clip_id else [], src)


def test_disposable_db_alembic_upgrade_downgrade_and_legacy_rows(tmp_path):
    """Phase 19.1: Verifies Alembic upgrade/downgrade/re-upgrade on a disposable DB with pre-Phase 19 rows."""
    import os
    import sqlite3

    db_path = tmp_path / "disposable_mig.db"
    alembic_exe = Path(settings.PROJECT_ROOT) / ".venv" / "Scripts" / "alembic.exe"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    subprocess.run(
        [str(alembic_exe), "upgrade", "35ab326bb098"],
        cwd=str(Path(settings.PROJECT_ROOT) / "backend"),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )

    vid_id = str(uuid.uuid4())
    clip_id = str(uuid.uuid4())
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        INSERT INTO videos (id, filename, original_filename, file_path, file_size_bytes,
                            duration_seconds, width, height, aspect_ratio, fps, video_codec, status)
        VALUES (?, 'leg.mp4', 'leg.mp4', 'storage/uploads/leg.mp4', 1000, 20.0, 1280, 720, '16:9', 30.0, 'h264', 'READY')
        """,
        (vid_id,),
    )
    conn.execute(
        """
        INSERT INTO clips (id, video_id, title, start_ms, end_ms, duration_ms, aspect_ratio_mode,
                           subtitle_enabled, subtitle_style_preset, subtitle_font_family, subtitle_font_size,
                           subtitle_primary_color, subtitle_highlight_color, subtitle_outline_color,
                           subtitle_outline_width, subtitle_vertical_position, status,
                           output_path, output_filename, conversion_mode)
        VALUES (?, ?, 'Legacy Clip', 1000, 7000, 6000, 'BLUR_PAD', 1, 'KARAOKE_AMBER', 'Montserrat', 24,
                '#FFFFFF', '#FFD700', '#000000', 3, 'BOTTOM', 'COMPLETED', 'storage/clips/leg.mp4', 'leg.mp4', 'BLUR_PAD')
        """,
        (clip_id, vid_id),
    )
    conn.commit()
    conn.close()

    # Upgrade to head (22ca2040e8ea)
    subprocess.run(
        [str(alembic_exe), "upgrade", "head"],
        cwd=str(Path(settings.PROJECT_ROOT) / "backend"),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    conn = sqlite3.connect(str(db_path))
    cols = [r[1] for r in conn.execute("PRAGMA table_info(clips)").fetchall()]
    row = conn.execute(
        "SELECT rendered_start_ms, rendered_end_ms, rendered_conversion_mode, status FROM clips WHERE id=?",
        (clip_id,),
    ).fetchone()
    conn.close()
    assert {"rendered_start_ms", "rendered_end_ms", "rendered_conversion_mode"}.issubset(cols)
    assert row == (None, None, None, "COMPLETED")

    # Downgrade to 35ab326bb098 & re-upgrade to head
    subprocess.run(
        [str(alembic_exe), "downgrade", "35ab326bb098"],
        cwd=str(Path(settings.PROJECT_ROOT) / "backend"),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        [str(alembic_exe), "upgrade", "head"],
        cwd=str(Path(settings.PROJECT_ROOT) / "backend"),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    conn = sqlite3.connect(str(db_path))
    cols_final = [r[1] for r in conn.execute("PRAGMA table_info(clips)").fetchall()]
    preserved = conn.execute("SELECT title, status FROM clips WHERE id=?", (clip_id,)).fetchone()
    conn.close()
    assert "rendered_start_ms" in cols_final
    assert preserved == ("Legacy Clip", "COMPLETED")


@pytest.mark.asyncio
async def test_phase19_1_rerender_failure_preservation_and_validation_edges(
    phase19_source_media,
    tmp_path,
    async_client: AsyncClient,
    monkeypatch,
):
    """Phase 19.1: Verifies validation edges, atomic replace preservation, temp cleanup, and media_needs_rerender."""
    import hashlib
    import os
    from backend.app.services.clip_generation import generator as gen_mod

    v_id = str(uuid.uuid4())
    src = tmp_path / f"{v_id}.mp4"
    shutil.copy(phase19_source_media, src)
    await _seed_video(v_id, src, duration_seconds=12.0)

    clip_id = None
    try:
        gen_res = await async_client.post(
            "/api/v1/clips/generate",
            json={
                "video_id": v_id,
                "title": "Preservation Target",
                "start_ms": 0,
                "end_ms": 6000,
                "conversion_mode": "BLUR_PAD",
                "force_cpu": True,
            },
        )
        assert gen_res.status_code == 202
        clip_id = gen_res.json()["clip_id"]
        job_id = gen_res.json()["job_id"]

        for _ in range(60):
            await asyncio.sleep(0.25)
            j_res = await async_client.get(f"/api/v1/jobs/{job_id}")
            if j_res.json()["status"] in ("COMPLETED", "FAILED"):
                break

        clip_file = settings.CLIPS_DIR / f"{clip_id}.mp4"
        assert clip_file.exists()
        orig_sha = hashlib.sha256(clip_file.read_bytes()).hexdigest()

        # Validation matrix (status, conflicting framing, negative end, title > 255)
        for bad_payload in [
            {"start_ms": -50, "end_ms": 6000},
            {"start_ms": 0, "end_ms": -50},
            {"start_ms": 4000, "end_ms": 4000},
            {"title": "X" * 256},
            {"conversion_mode": "BLUR_PAD", "aspect_ratio_mode": "CROP_CENTER"},
            {"status": "NOT_A_REAL_STATUS"},
        ]:
            res = await async_client.patch(f"/api/v1/clips/{clip_id}", json=bad_payload)
            assert res.status_code == 422, f"Expected 422 for {bad_payload}, got {res.status_code}"

        # Mock os.replace failure during in-place promotion -> old valid MP4 MUST survive!
        real_replace = os.replace

        def fail_promote(src_p, dst_p):
            if str(dst_p).endswith(f"{clip_id}.mp4"):
                raise PermissionError("Simulated locked stream handle")
            return real_replace(src_p, dst_p)

        monkeypatch.setattr(gen_mod.os, "replace", fail_promote)
        fail_render = await async_client.post(
            f"/api/v1/clips/{clip_id}/render",
            json={"start_ms": 1000, "end_ms": 8000, "force_cpu": True},
        )
        assert fail_render.status_code == 202
        fail_job_id = fail_render.json()["job_id"]
        for _ in range(60):
            await asyncio.sleep(0.25)
            j_fail = await async_client.get(f"/api/v1/jobs/{fail_job_id}")
            if j_fail.json()["status"] in ("COMPLETED", "FAILED"):
                break
        assert j_fail.json()["status"] == "FAILED"
        monkeypatch.undo()

        # Existing intermediate file is untouched, temp file cleaned, media_needs_rerender True!
        assert clip_file.exists()
        assert hashlib.sha256(clip_file.read_bytes()).hexdigest() == orig_sha
        assert not (settings.TEMP_DIR / f"{clip_id}.tmp.mp4").exists()

        after_fail = (await async_client.get(f"/api/v1/clips/{clip_id}")).json()
        assert after_fail["status"] == "FAILED"
        assert after_fail["media_needs_rerender"] is True
        assert after_fail["rendered_start_ms"] == 0
        assert after_fail["rendered_end_ms"] == 6000
    finally:
        await _cleanup_video_and_assets(v_id, [clip_id] if clip_id else [], src)


@pytest.mark.asyncio
async def test_phase19_1_subtitle_resync_style_preservation_and_out_of_range_guard(
    phase19_source_media,
    tmp_path,
    async_client: AsyncClient,
):
    """Phase 19.1: Preserves preset/overrides on re-sync and blocks burn-in when events exceed shrunk clip duration."""
    from backend.app.models.transcript import Transcript
    from backend.app.models.transcript_segment import TranscriptSegment

    v_id = str(uuid.uuid4())
    tx_id = str(uuid.uuid4())
    src = tmp_path / f"{v_id}.mp4"
    shutil.copy(phase19_source_media, src)
    await _seed_video(v_id, src, duration_seconds=12.0)

    async with AsyncSessionLocal() as session:
        session.add(
            Transcript(
                id=tx_id,
                video_id=v_id,
                language="en",
                model_name="base",
                compute_type="float16",
                full_text="Intro part Later part",
                word_count=4,
                segment_count=2,
                status="COMPLETED",
                is_active=True,
            )
        )
        session.add_all([
            TranscriptSegment(
                id=str(uuid.uuid4()),
                transcript_id=tx_id,
                segment_index=0,
                start_ms=400,
                end_ms=2600,
                text="Intro part",
                words_json=json.dumps([
                    {"word": "Intro", "start_ms": 400, "end_ms": 1400, "prob": 0.99},
                    {"word": "part", "start_ms": 1500, "end_ms": 2600, "prob": 0.99},
                ]),
            ),
            TranscriptSegment(
                id=str(uuid.uuid4()),
                transcript_id=tx_id,
                segment_index=1,
                start_ms=7000,
                end_ms=9500,
                text="Later part",
                words_json=json.dumps([
                    {"word": "Later", "start_ms": 7000, "end_ms": 8200, "prob": 0.99},
                    {"word": "part", "start_ms": 8300, "end_ms": 9500, "prob": 0.99},
                ]),
            ),
        ])
        await session.commit()

    clip_id = None
    try:
        gen_res = await async_client.post(
            "/api/v1/clips/generate",
            json={
                "video_id": v_id,
                "title": "Sync Regression Clip",
                "start_ms": 0,
                "end_ms": 10000,
                "conversion_mode": "BLUR_PAD",
                "force_cpu": True,
            },
        )
        clip_id = gen_res.json()["clip_id"]
        job_id = gen_res.json()["job_id"]
        for _ in range(60):
            await asyncio.sleep(0.25)
            if (await async_client.get(f"/api/v1/jobs/{job_id}")).json()["status"] in ("COMPLETED", "FAILED"):
                break

        # Generate initial track, update style + custom override
        g1 = await async_client.post(f"/api/v1/clips/{clip_id}/subtitles/generate", json={"preset_name": "KARAOKE_AMBER"})
        assert g1.status_code == 201
        assert len(g1.json()["events"]) == 2

        st = await async_client.put(
            f"/api/v1/clips/{clip_id}/subtitles/style",
            json={"preset_name": "BOLD", "custom_style_overrides": {"font_size": 76}},
        )
        assert st.status_code == 200

        # Shrink clip boundaries & re-render in place (events NOT silently discarded)
        rr = await async_client.post(
            f"/api/v1/clips/{clip_id}/render",
            json={"start_ms": 0, "end_ms": 5500, "force_cpu": True},
        )
        rr_job = rr.json()["job_id"]
        for _ in range(60):
            await asyncio.sleep(0.25)
            if (await async_client.get(f"/api/v1/jobs/{rr_job}")).json()["status"] in ("COMPLETED", "FAILED"):
                break

        # Existing event [7000..9500] still intact in DB, and burn-in is rejected with 409
        t_cur = (await async_client.get(f"/api/v1/clips/{clip_id}/subtitles")).json()
        assert len(t_cur["events"]) == 2
        blocked = await async_client.post(f"/api/v1/clips/{clip_id}/export", json={"force_cpu": True})
        assert blocked.status_code == 409
        assert "exceeds current clip duration" in blocked.json()["detail"]

        # Re-sync omitting preset_name preserves BOLD + font_size=76 and syncs events to [0, 5500]
        g2 = await async_client.post(f"/api/v1/clips/{clip_id}/subtitles/generate", json={})
        assert g2.status_code == 201
        resynced = g2.json()
        assert resynced["preset_name"] == "BOLD"
        assert resynced["custom_style_overrides"] == {"font_size": 76}
        assert len(resynced["events"]) == 1
        assert resynced["events"][0]["end_ms"] <= 5500
    finally:
        await _cleanup_video_and_assets(v_id, [clip_id] if clip_id else [], src)
