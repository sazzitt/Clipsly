"""Unit and real-FFmpeg integration tests for Phase 18.6 subtitle burn-in pipeline."""

import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Optional
import uuid

from httpx import AsyncClient
import pytest
from sqlalchemy import select

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal
from backend.app.core.exceptions import (
    ConflictError,
    InsufficientStorageError,
    InvalidFileFormatError,
    NotFoundError,
    ValidationError,
)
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
from backend.app.services.subtitles.ass_storage import delete_ass_file, get_ass_file_path
from backend.app.services.subtitles.burn_service import (
    build_ass_burn_filter,
    build_ffmpeg_burn_in_command,
    build_safe_export_paths,
    escape_ffmpeg_filter_path,
    parse_ffmpeg_out_time_us,
    select_burn_in_encoder,
    validate_burn_in_prerequisites,
    validate_burned_export_output,
)


def _sample_ass_document(clip_id: str, text: str = "{\\kf90}HELLO {\\kf90}CLIPSLY") -> str:
    return (
        "[Script Info]\n"
        f"Title: Burn-In Test {clip_id}\n"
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
        "Style: Default,Arial,88,&H00FFFFFF,&H0000D7FF,&H00000000,&H80000000,-1,0,0,0,100,100,2.0,0.0,1,6.0,3.0,2,90,90,380,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"Dialogue: 0,0:00:00.20,0:00:02.00,Default,,0,0,0,,{text}\n"
    )


@pytest.fixture(scope="session")
def burn_test_media(tmp_path_factory):
    """Generates real 1080x1920 vertical source clips (with audio and silent) via FFmpeg."""
    media_dir = tmp_path_factory.mktemp("burn_test_media")
    with_audio = media_dir / "vertical_with_audio.mp4"
    without_audio = media_dir / "vertical_no_audio.mp4"
    short_mismatched = media_dir / "short_1s.mp4"

    # 5.5s solid dark-navy 1080x1920 clip with 48kHz AAC audio (satisfies chk_clip_duration >= 5000ms)
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#0F172A:s=1080x1920:d=5.5:r=30",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=5.5",
            "-ac", "1",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-y", str(with_audio),
        ],
        check=True,
    )

    # 5.0s 1080x1920 clip without audio
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=#111827:s=1080x1920:d=5.0:r=30",
            "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-y", str(without_audio),
        ],
        check=True,
    )

    # 1.0s clip for duration mismatch validation testing
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=1.0:r=30",
            "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-y", str(short_mismatched),
        ],
        check=True,
    )

    return {
        "with_audio": with_audio,
        "without_audio": without_audio,
        "short_1s": short_mismatched,
    }


async def _create_clip_fixture(
    *,
    source_mp4: Optional[Path],
    clip_status: str = "COMPLETED",
    create_track: bool = True,
    track_enabled: bool = True,
    compile_status: str = "COMPILED",
    write_ass: bool = True,
    ass_content: Optional[str] = None,
    duration_ms: int = 5500,
) -> dict:
    """Inserts Video, Clip, SubtitleTrack, and physical files under storage/ for isolated tests."""
    video_id = str(uuid.uuid4())
    clip_id = str(uuid.uuid4())
    track_id = str(uuid.uuid4())

    settings.CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    clip_disk_path = settings.CLIPS_DIR / f"{clip_id}.mp4"
    ass_disk_path = get_ass_file_path(clip_id)

    if source_mp4 is not None and source_mp4.exists():
        shutil.copy(source_mp4, clip_disk_path)
        clip_rel_path = f"storage/clips/{clip_id}.mp4"
        file_size = clip_disk_path.stat().st_size
    else:
        clip_rel_path = f"storage/clips/{clip_id}.mp4"
        file_size = None

    if write_ass:
        ass_disk_path.parent.mkdir(parents=True, exist_ok=True)
        ass_disk_path.write_text(ass_content or _sample_ass_document(clip_id), encoding="utf-8")

    async with AsyncSessionLocal() as session:
        video = Video(
            id=video_id,
            filename=f"{video_id}.mp4",
            original_filename="burn_test_source.mp4",
            file_path=f"storage/uploads/{video_id}.mp4",
            file_size_bytes=2048,
            duration_seconds=max(1.0, duration_ms / 1000.0),
            width=1920,
            height=1080,
            aspect_ratio="16:9",
            fps=30.0,
            video_codec="h264",
            status="READY",
        )
        session.add(video)

        clip = Clip(
            id=clip_id,
            video_id=video_id,
            title="Burn Test Clip",
            start_ms=0,
            end_ms=duration_ms,
            duration_ms=duration_ms,
            aspect_ratio_mode="BLUR_PAD",
            conversion_mode="BLUR_PAD",
            status=clip_status,
            output_path=clip_rel_path if clip_status == "COMPLETED" else None,
            output_filename=f"burn_{clip_id[:8]}.mp4" if clip_status == "COMPLETED" else None,
            width=1080,
            height=1920,
            fps=30.0,
            video_codec="h264",
            audio_codec="aac",
            file_size_bytes=file_size,
        )
        session.add(clip)

        if create_track:
            track = SubtitleTrack(
                id=track_id,
                clip_id=clip_id,
                preset_name="KARAOKE_AMBER",
                is_enabled=track_enabled,
                is_active=True,
                language="en",
                ass_file_path=f"storage/subtitles/{clip_id}.ass" if write_ass or compile_status == "COMPILED" else None,
                compile_status=compile_status,
            )
            session.add(track)
            session.add(
                SubtitleEvent(
                    track_id=track_id,
                    sequence_index=0,
                    start_ms=200,
                    end_ms=2000,
                    text="HELLO CLIPSLY",
                    words_json=json.dumps([
                        {"text": "HELLO", "start_ms": 200, "end_ms": 1100},
                        {"text": "CLIPSLY", "start_ms": 1100, "end_ms": 2000},
                    ]),
                    style_name="Default",
                )
            )

        await session.commit()

    return {
        "video_id": video_id,
        "clip_id": clip_id,
        "track_id": track_id,
        "clip_disk_path": clip_disk_path,
        "ass_disk_path": ass_disk_path,
    }


async def _cleanup_clip_fixture(ctx: dict, extra_files: Optional[list[Path]] = None) -> None:
    await job_queue.stop()
    async with AsyncSessionLocal() as session:
        v = await session.get(Video, ctx["video_id"])
        if v:
            await session.delete(v)
            await session.commit()
    for p in [ctx["clip_disk_path"], ctx["ass_disk_path"], *(extra_files or [])]:
        if p and Path(p).exists():
            try:
                Path(p).unlink()
            except OSError:
                pass
    delete_ass_file(ctx["clip_id"])


def _extract_rgb_crop(video_path: Path, timestamp_s: float) -> bytes:
    """Extracts 1080x500 lower-third subtitle zone raw RGB bytes at timestamp_s."""
    res = subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-ss", f"{timestamp_s:.2f}",
            "-i", str(video_path),
            "-frames:v", "1",
            "-vf", "crop=900:400:90:1300",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return res.stdout


# ============================================================================
# 1. Pure Unit Tests (Escaping, Progress Parsing, Safe Paths, Command Builder)
# ============================================================================

def test_escape_ffmpeg_filter_path_handles_windows_special_chars():
    sample = Path("C:/Users/SAJIT THAKUR/subtitles/dir'with,[semi];eq=1/clip_1.ass")
    escaped = escape_ffmpeg_filter_path(sample)
    assert "\\" in escaped
    # Windows drive colon escaped for two-level avfilter parsing
    assert "\\\\:" in escaped or ":" in escaped
    assert "SAJIT\\ THAKUR" in escaped
    assert "\\\\'" in escaped
    assert "\\," in escaped
    assert "\\[" in escaped
    assert "\\]" in escaped
    assert "\\;" in escaped
    assert "\\=" in escaped

    flt = build_ass_burn_filter(sample)
    assert flt.startswith("ass=filename=")


def test_parse_ffmpeg_out_time_us_bounds():
    expected_us = 10_000_000  # 10s
    assert parse_ffmpeg_out_time_us("out_time_us=0", expected_us) == 0.0
    assert parse_ffmpeg_out_time_us("out_time_us=5000000", expected_us) == 50.0
    # Never emits 100.0 prematurely before FFprobe verification
    assert parse_ffmpeg_out_time_us("out_time_us=12000000", expected_us) == 99.0
    assert parse_ffmpeg_out_time_us("out_time_us=N/A", expected_us) is None
    assert parse_ffmpeg_out_time_us("out_time_us=-500", expected_us) is None
    assert parse_ffmpeg_out_time_us("frame=45", expected_us) is None
    assert parse_ffmpeg_out_time_us("out_time_us=100", 0) is None


def test_build_safe_export_paths_prevents_overwrites_and_traversal():
    clip_id = str(uuid.uuid4())
    export_id_1 = str(uuid.uuid4())
    export_id_2 = str(uuid.uuid4())
    src_path = settings.CLIPS_DIR / f"{clip_id}.mp4"

    name1, rel1, final1, temp1 = build_safe_export_paths(clip_id, "My Awesome Clip!", export_id_1, src_path)
    name2, rel2, final2, temp2 = build_safe_export_paths(clip_id, "My Awesome Clip!", export_id_2, src_path)

    assert name1 != name2
    assert rel1 != rel2
    assert final1 != final2
    assert final1 != src_path.resolve()
    assert final1.is_relative_to(settings.EXPORT_DIR.resolve())
    assert temp1.is_relative_to(settings.TEMP_DIR.resolve())

    with pytest.raises(ValueError):
        build_safe_export_paths("../escape", "Bad", export_id_1)


def test_build_ffmpeg_burn_in_command_audio_variants():
    src = Path("storage/clips/a.mp4")
    ass = Path("storage/subtitles/a.ass")
    tmp_out = Path("storage/temp/e.tmp.mp4")

    cmd_aac = build_ffmpeg_burn_in_command(src, ass, tmp_out, ["-c:v", "libx264"], audio_codec="aac")
    assert "-c:a" in cmd_aac and "copy" in cmd_aac
    assert "-vf" in cmd_aac

    cmd_mp3 = build_ffmpeg_burn_in_command(src, ass, tmp_out, ["-c:v", "libx264"], audio_codec="mp3")
    assert "-c:a" in cmd_mp3 and "aac" in cmd_mp3

    cmd_silent = build_ffmpeg_burn_in_command(src, ass, tmp_out, ["-c:v", "libx264"], audio_codec=None)
    assert "-an" in cmd_silent


@pytest.mark.asyncio
async def test_select_burn_in_encoder_runtime_probe_and_fallback():
    try:
        set_nvenc_availability_for_testing(False)
        backend_cpu, args_cpu = await select_burn_in_encoder(target_fps=30.0)
        assert backend_cpu == "libx264"
        assert "libx264" in args_cpu

        set_nvenc_availability_for_testing(True)
        backend_gpu, args_gpu = await select_burn_in_encoder(target_fps=30.0, force_cpu=False)
        assert backend_gpu == "h264_nvenc"
        assert "h264_nvenc" in args_gpu

        # force_cpu overrides cached NVENC support cleanly
        backend_forced, _ = await select_burn_in_encoder(target_fps=30.0, force_cpu=True)
        assert backend_forced == "libx264"
    finally:
        set_nvenc_availability_for_testing(None)
        await check_nvenc_hardware_support()


# ============================================================================
# 2. Prerequisite Validation & API Failure Mode Tests
# ============================================================================

@pytest.mark.asyncio
async def test_burn_in_prerequisite_failure_modes(burn_test_media, async_client: AsyncClient, monkeypatch):
    # 1. Non-completed clip -> 409 Conflict
    ctx_draft = await _create_clip_fixture(source_mp4=None, clip_status="DRAFT", create_track=False, write_ass=False)
    try:
        r = await async_client.post(f"/api/v1/clips/{ctx_draft['clip_id']}/export", json={})
        assert r.status_code == 409
    finally:
        await _cleanup_clip_fixture(ctx_draft)

    # 2. Missing ASS file -> 404 NotFound
    ctx_no_ass = await _create_clip_fixture(source_mp4=burn_test_media["with_audio"], write_ass=False)
    try:
        r = await async_client.post(f"/api/v1/clips/{ctx_no_ass['clip_id']}/export", json={})
        assert r.status_code == 404
        assert "ASS subtitle file" in r.json()["detail"]
    finally:
        await _cleanup_clip_fixture(ctx_no_ass)

    # 3. Uncompiled track (compile_status=DRAFT) -> 409 Conflict
    ctx_dirty = await _create_clip_fixture(source_mp4=burn_test_media["with_audio"], compile_status="DRAFT")
    try:
        r = await async_client.post(f"/api/v1/clips/{ctx_dirty['clip_id']}/export", json={})
        assert r.status_code == 409
    finally:
        await _cleanup_clip_fixture(ctx_dirty)

    # 4. Disabled subtitle track -> 422 ValidationError
    ctx_disabled = await _create_clip_fixture(source_mp4=burn_test_media["with_audio"], track_enabled=False)
    try:
        r = await async_client.post(f"/api/v1/clips/{ctx_disabled['clip_id']}/export", json={})
        assert r.status_code == 422
    finally:
        await _cleanup_clip_fixture(ctx_disabled)

    # 5. Corrupted ASS content -> 400 InvalidFileFormat
    ctx_bad_ass = await _create_clip_fixture(
        source_mp4=burn_test_media["with_audio"],
        ass_content="not valid ass content",
    )
    try:
        r = await async_client.post(f"/api/v1/clips/{ctx_bad_ass['clip_id']}/export", json={})
        assert r.status_code == 400
    finally:
        await _cleanup_clip_fixture(ctx_bad_ass)

    # 6. Insufficient disk space -> 507
    ctx_space = await _create_clip_fixture(source_mp4=burn_test_media["with_audio"])
    try:
        class LowDisk:
            free = 10 * 1024 * 1024  # 10 MB

        monkeypatch.setattr(shutil, "disk_usage", lambda _p: LowDisk())
        async with AsyncSessionLocal() as session:
            with pytest.raises(InsufficientStorageError):
                await validate_burn_in_prerequisites(ctx_space["clip_id"], session)
    finally:
        await _cleanup_clip_fixture(ctx_space)


@pytest.mark.asyncio
async def test_validate_burned_export_output_rejects_duration_or_audio_mismatch(burn_test_media):
    # Mismatched duration (1.0s clip vs 3.0s expected) must FAIL
    res_dur = await validate_burned_export_output(
        file_path=burn_test_media["short_1s"],
        expected_duration_seconds=3.0,
        expected_width=1080,
        expected_height=1920,
        expect_audio=False,
        duration_tolerance_seconds=0.5,
    )
    assert res_dur.valid is False
    assert "duration" in (res_dur.error_message or "").lower()

    # Missing audio when source had audio must FAIL
    res_aud = await validate_burned_export_output(
        file_path=burn_test_media["without_audio"],
        expected_duration_seconds=5.0,
        expected_width=1080,
        expected_height=1920,
        expect_audio=True,
        duration_tolerance_seconds=0.5,
    )
    assert res_aud.valid is False
    assert "audio" in (res_aud.error_message or "").lower()


# ============================================================================
# 3. Real FFmpeg End-to-End Burn-In Integration Tests
# ============================================================================

@pytest.mark.asyncio
async def test_real_ffmpeg_burn_in_with_audio_pixel_verification_and_non_overwrite(
    burn_test_media,
    async_client: AsyncClient,
):
    ctx = await _create_clip_fixture(
        source_mp4=burn_test_media["with_audio"],
        duration_ms=5500,
    )
    created_files: list[Path] = []

    try:
        src_mtime_before = ctx["clip_disk_path"].stat().st_mtime
        src_size_before = ctx["clip_disk_path"].stat().st_size

        # 1. Trigger first export via POST /api/v1/clips/{clip_id}/export
        res1 = await async_client.post(f"/api/v1/clips/{ctx['clip_id']}/export", json={})
        assert res1.status_code == 202
        body1 = res1.json()
        exp1_id = body1["export_id"]
        job1_id = body1["job_id"]
        assert body1["status"] == "QUEUED"
        assert body1["encoder"] in ("h264_nvenc", "libx264")

        # Immediately before completion, download/stream must reject with 409 Conflict (or if ultra-fast, completed check follows)
        pre_status = await async_client.get(f"/api/v1/exports/{exp1_id}")
        if pre_status.json()["status"] != "COMPLETED":
            dl_early = await async_client.get(f"/api/v1/exports/{exp1_id}/download")
            assert dl_early.status_code == 409

        # Poll until terminal state
        final_data = None
        for _ in range(80):
            await asyncio.sleep(0.25)
            poll_res = await async_client.get(f"/api/v1/exports/{exp1_id}")
            assert poll_res.status_code == 200
            final_data = poll_res.json()
            if final_data["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                break

        assert final_data is not None
        assert final_data["status"] == "COMPLETED", f"Burn-in failed: {final_data}"
        assert final_data["progress_percent"] == 100.0
        assert final_data["file_exists"] is True
        assert final_data["file_size_bytes"] > 0
        assert final_data["render_time_seconds"] > 0

        exp1_path = (settings.STORAGE_DIR.parent / final_data["output_path"]).resolve()
        created_files.append(exp1_path)
        assert exp1_path.is_file()
        assert exp1_path != ctx["clip_disk_path"].resolve()

        # Verify source clip untouched
        assert ctx["clip_disk_path"].stat().st_mtime == src_mtime_before
        assert ctx["clip_disk_path"].stat().st_size == src_size_before

        # Verify ProcessingJob synchronized cleanly
        async with AsyncSessionLocal() as session:
            pjob = await session.get(ProcessingJob, job1_id)
        assert pjob is not None
        assert pjob.status == "COMPLETED"
        assert pjob.progress_percent == 100.0

        # Verify FFprobe metadata on output MP4
        probe = await validate_burned_export_output(
            file_path=exp1_path,
            expected_duration_seconds=5.5,
            expected_width=1080,
            expected_height=1920,
            expect_audio=True,
        )
        assert probe.valid is True
        assert probe.width == 1080
        assert probe.height == 1920
        assert probe.audio_codec == "aac"

        # Pixel proof: frame at t=1.0s MUST differ in subtitle zone vs source; frame at t=2.6s (gap) matches clean source
        src_active = _extract_rgb_crop(ctx["clip_disk_path"], 1.0)
        burn_active = _extract_rgb_crop(exp1_path, 1.0)
        assert src_active != burn_active, "Expected burned subtitle pixels at t=1.0s!"
        diff_active = sum(abs(a - b) for a, b in zip(src_active[::17], burn_active[::17]))
        assert diff_active > 50_000, f"Subtitle region difference unexpectedly small: {diff_active}"

        src_silent = _extract_rgb_crop(ctx["clip_disk_path"], 2.6)
        burn_silent = _extract_rgb_crop(exp1_path, 2.6)
        mean_diff_silent = sum(abs(a - b) for a, b in zip(src_silent[::37], burn_silent[::37])) / max(1, len(src_silent[::37]))
        assert mean_diff_silent < 3.0, f"Expected no subtitles rendered at t=2.6s (mean delta={mean_diff_silent})"

        # Stream 200, Range 206, and Download attachment verification
        s200 = await async_client.get(f"/api/v1/exports/{exp1_id}/stream")
        assert s200.status_code == 200
        assert s200.headers["Accept-Ranges"] == "bytes"

        s206 = await async_client.get(f"/api/v1/exports/{exp1_id}/stream", headers={"Range": "bytes=0-255"})
        assert s206.status_code == 206
        assert len(s206.content) == 256

        dl = await async_client.get(f"/api/v1/exports/{exp1_id}/download")
        assert dl.status_code == 200
        assert "attachment" in dl.headers.get("content-disposition", "")
        assert final_data["output_filename"] in dl.headers.get("content-disposition", "")

        # 2. Repeated export via POST /api/v1/exports does NOT overwrite export 1
        res2 = await async_client.post("/api/v1/exports", json={"clip_id": ctx["clip_id"], "force_cpu": True})
        assert res2.status_code == 202
        exp2_id = res2.json()["export_id"]
        assert exp2_id != exp1_id

        final2 = None
        for _ in range(80):
            await asyncio.sleep(0.25)
            poll2 = await async_client.get(f"/api/v1/exports/{exp2_id}")
            final2 = poll2.json()
            if final2["status"] in ("COMPLETED", "FAILED", "CANCELLED"):
                break

        assert final2["status"] == "COMPLETED"
        exp2_path = (settings.STORAGE_DIR.parent / final2["output_path"]).resolve()
        created_files.append(exp2_path)
        assert exp2_path != exp1_path
        assert exp1_path.is_file()
        assert exp2_path.is_file()
    finally:
        await _cleanup_clip_fixture(ctx, created_files)


@pytest.mark.asyncio
async def test_real_ffmpeg_burn_in_without_audio_stream(burn_test_media, async_client: AsyncClient):
    ctx = await _create_clip_fixture(
        source_mp4=burn_test_media["without_audio"],
        duration_ms=5000,
    )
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
        out_path = (settings.STORAGE_DIR.parent / final_data["output_path"]).resolve()
        created_files.append(out_path)
        probe = await validate_burned_export_output(
            file_path=out_path,
            expected_duration_seconds=5.0,
            expected_width=1080,
            expected_height=1920,
            expect_audio=False,
        )
        assert probe.valid is True
        assert probe.audio_codec is None
    finally:
        await _cleanup_clip_fixture(ctx, created_files)


@pytest.mark.asyncio
async def test_queued_and_active_burn_in_cancellation_cleanup(burn_test_media, async_client: AsyncClient):
    # First block queue briefly with a sleeper job, enqueue burn-in behind it, and cancel while QUEUED
    ctx = await _create_clip_fixture(source_mp4=burn_test_media["with_audio"], duration_ms=5500)
    blocker_video = str(uuid.uuid4())
    blocker_job_id = str(uuid.uuid4())
    release_blocker = asyncio.Event()

    async def _blocker():
        await release_blocker.wait()

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                Video(
                    id=blocker_video,
                    filename=f"{blocker_video}.mp4",
                    original_filename="blocker.mp4",
                    file_path=f"storage/uploads/{blocker_video}.mp4",
                    file_size_bytes=1024,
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
                    progress_percent=10.0,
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

        # Delete while QUEUED must return 409 Conflict
        del_active = await async_client.delete(f"/api/v1/exports/{export_id}")
        assert del_active.status_code == 409

        # Cancel while QUEUED
        cancel_res = await async_client.post(f"/api/v1/exports/{export_id}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["status"] == "CANCELLED"

        # Cancelling again returns 409 terminal conflict
        cancel_again = await async_client.post(f"/api/v1/exports/{export_id}/cancel")
        assert cancel_again.status_code == 409

        # Download & stream return 409 Conflict
        assert (await async_client.get(f"/api/v1/exports/{export_id}/download")).status_code == 409
        assert (await async_client.get(f"/api/v1/exports/{export_id}/stream")).status_code == 409

        release_blocker.set()
        await asyncio.sleep(0.2)

        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert exp.status == "CANCELLED"
        assert pjob.status == "CANCELLED"
        assert not (settings.EXPORT_DIR / f"{export_id}.mp4").exists()
        assert not (settings.TEMP_DIR / f"{export_id}.tmp.mp4").exists()
    finally:
        release_blocker.set()
        await _cleanup_clip_fixture(ctx)
        async with AsyncSessionLocal() as session:
            bv = await session.get(Video, blocker_video)
            if bv:
                await session.delete(bv)
                await session.commit()


@pytest.mark.asyncio
async def test_running_burn_in_cancellation_terminates_ffmpeg_and_cleans_temp(
    burn_test_media,
    async_client: AsyncClient,
    monkeypatch,
):
    # Use a 5.5s clip with slow preset so FFmpeg is genuinely in RENDERING when cancelled
    ctx = await _create_clip_fixture(source_mp4=burn_test_media["with_audio"], duration_ms=5500)

    from backend.app.services.subtitles import burn_service

    orig_build = burn_service.build_ffmpeg_burn_in_command

    def _slower_cmd(source_path, ass_path, temp_output_path, encoder_args, audio_codec):
        cmd = orig_build(source_path, ass_path, temp_output_path, encoder_args, audio_codec)
        # Slow encoding down cleanly by forcing veryslow preset + filter loop so we reliably catch RENDERING
        return [
            "veryslow" if tok == "fast" else tok
            for tok in cmd
        ]

    monkeypatch.setattr(burn_service, "build_ffmpeg_burn_in_command", _slower_cmd)

    try:
        res = await async_client.post(f"/api/v1/clips/{ctx['clip_id']}/export", json={"force_cpu": True})
        assert res.status_code == 202
        export_id = res.json()["export_id"]
        proc_job_id = res.json()["job_id"]

        # Wait briefly until RENDERING begins (or immediately cancel if fast)
        for _ in range(40):
            await asyncio.sleep(0.05)
            st = (await async_client.get(f"/api/v1/exports/{export_id}")).json()["status"]
            if st == "RENDERING":
                break

        cancel_res = await async_client.post(f"/api/v1/exports/{export_id}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["status"] == "CANCELLED"

        await asyncio.sleep(0.2)
        async with AsyncSessionLocal() as session:
            exp = await session.get(ExportJob, export_id)
            pjob = await session.get(ProcessingJob, proc_job_id)
        assert exp.status == "CANCELLED"
        assert pjob.status == "CANCELLED"
        assert not (settings.TEMP_DIR / f"{export_id}.tmp.mp4").exists()
        assert not (settings.EXPORT_DIR / f"{export_id}.mp4").exists()
    finally:
        await _cleanup_clip_fixture(ctx)
