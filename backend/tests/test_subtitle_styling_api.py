"""Tests for Subtitle Styling and Font API Endpoints (Phase 18.4)."""

import json
import uuid
import pytest
from httpx import AsyncClient

from backend.app.core.database import AsyncSessionLocal
from backend.app.models.clip import Clip
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.video import Video
from backend.app.services.subtitles.ass_storage import delete_ass_file


@pytest.mark.asyncio
async def test_get_presets_returns_all_six(async_client: AsyncClient):
    """GET /api/v1/subtitles/presets returns list of 6 presets."""
    res = await async_client.get("/api/v1/subtitles/presets")
    assert res.status_code == 200
    data = res.json()
    assert data["total"] == 6
    assert len(data["presets"]) == 6
    preset_ids = [p["id"] for p in data["presets"]]
    assert "MINIMAL" in preset_ids
    assert "MODERN" in preset_ids
    assert "BOLD" in preset_ids
    assert "KARAOKE_AMBER" in preset_ids
    assert "PODCAST" in preset_ids
    assert "CINEMATIC" in preset_ids
    # Verify web hex colors are included
    for p in data["presets"]:
        assert "primary_color_hex" in p
        assert p["primary_color_hex"].startswith("#")


@pytest.mark.asyncio
async def test_get_preset_by_id(async_client: AsyncClient):
    """GET /api/v1/subtitles/presets/{preset_id} returns preset details or 404."""
    # Success case
    res = await async_client.get("/api/v1/subtitles/presets/MODERN")
    assert res.status_code == 200
    p = res.json()
    assert p["id"] == "MODERN"
    assert p["font_family"] == "Montserrat"
    assert p["karaoke_mode"] == "kf"

    # Case-insensitive
    res_lower = await async_client.get("/api/v1/subtitles/presets/modern")
    assert res_lower.status_code == 200
    assert res_lower.json()["id"] == "MODERN"

    # 404 case
    res_404 = await async_client.get("/api/v1/subtitles/presets/NON_EXISTENT_PRESET")
    assert res_404.status_code == 404


@pytest.mark.asyncio
async def test_list_fonts_and_validate(async_client: AsyncClient):
    """GET /api/v1/subtitles/fonts and POST /api/v1/subtitles/fonts/validate."""
    res_fonts = await async_client.get("/api/v1/subtitles/fonts")
    assert res_fonts.status_code == 200
    fonts_data = res_fonts.json()
    assert fonts_data["total"] > 0
    assert len(fonts_data["fonts"]) > 0

    # Validate installed font (e.g. Arial)
    res_val = await async_client.post(
        "/api/v1/subtitles/fonts/validate",
        json={"font_family": "Arial"},
    )
    assert res_val.status_code == 200
    val_data = res_val.json()
    assert val_data["font_family"] == "Arial"
    assert val_data["is_available"] is True
    assert val_data["is_fallback"] is False

    # Validate non-installed font
    res_val_fake = await async_client.post(
        "/api/v1/subtitles/fonts/validate",
        json={"font_family": "FakeFontDoesNotExist999"},
    )
    assert res_val_fake.status_code == 200
    val_fake_data = res_val_fake.json()
    assert val_fake_data["is_available"] is False
    assert val_fake_data["is_fallback"] is True
    assert val_fake_data["resolved_font"] != ""


@pytest.mark.asyncio
async def test_clip_subtitle_style_lifecycle(async_client: AsyncClient):
    """Verifies GET, PUT, and POST /reset for /api/v1/clips/{clip_id}/subtitles/style."""
    video_id = str(uuid.uuid4())
    clip_id = str(uuid.uuid4())
    track_id = str(uuid.uuid4())
    ev_id = str(uuid.uuid4())

    async with AsyncSessionLocal() as session:
        video = Video(
            id=video_id,
            filename=f"{video_id}.mp4",
            original_filename="style_test.mp4",
            file_path=f"storage/uploads/{video_id}.mp4",
            file_size_bytes=1024,
            duration_seconds=30.0,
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
            title="Style Test Clip",
            start_ms=0,
            end_ms=5000,
            duration_ms=5000,
            aspect_ratio_mode="BLUR_PAD",
            conversion_mode="BLUR_PAD",
            status="DRAFT",
        )
        session.add(clip)

        track = SubtitleTrack(
            id=track_id,
            clip_id=clip_id,
            preset_name="KARAOKE_AMBER",
            is_enabled=True,
            is_active=True,
            compile_status="DRAFT",
        )
        session.add(track)

        ev = SubtitleEvent(
            id=ev_id,
            track_id=track_id,
            sequence_index=0,
            start_ms=1000,
            end_ms=3000,
            text="Testing subtitle styling",
            words_json='[{"text":"Testing","start_ms":1000,"end_ms":1800},{"text":"subtitle","start_ms":1800,"end_ms":2400},{"text":"styling","start_ms":2400,"end_ms":3000}]',
        )
        session.add(ev)
        await session.commit()

    try:
        # 1. GET style
        get_res = await async_client.get(f"/api/v1/clips/{clip_id}/subtitles/style")
        assert get_res.status_code == 200
        style_data = get_res.json()
        assert style_data["clip_id"] == clip_id
        assert style_data["preset_name"] == "KARAOKE_AMBER"
        assert style_data["custom_style_overrides"] is None
        assert "resolved_style" in style_data
        assert style_data["resolved_style"]["karaoke_mode"] == "kf"

        # 2. PUT style (switch to BOLD with custom font size and primary color)
        put_res = await async_client.put(
            f"/api/v1/clips/{clip_id}/subtitles/style",
            json={
                "preset_name": "BOLD",
                "custom_style_overrides": {
                    "font_size": 96,
                    "primary_color": "#FF00FF",
                },
                "recompile": True,
            },
        )
        assert put_res.status_code == 200
        updated = put_res.json()
        assert updated["preset_name"] == "BOLD"
        assert updated["custom_style_overrides"]["font_size"] == 96
        assert updated["resolved_style"]["font_size"] == 96
        assert updated["resolved_style"]["primary_color"] == "&H00FF00FF"

        # Verify compiled .ass document reflected the changes
        ass_res = await async_client.get(f"/api/v1/clips/{clip_id}/subtitles.ass")
        assert ass_res.status_code == 200
        assert "96" in ass_res.text
        assert "&H00FF00FF" in ass_res.text

        # 3. POST reset style
        reset_res = await async_client.post(f"/api/v1/clips/{clip_id}/subtitles/style/reset")
        assert reset_res.status_code == 200
        reset_data = reset_res.json()
        assert reset_data["preset_name"] == "BOLD"
        assert reset_data["custom_style_overrides"] is None
        # Default BOLD font size is 92
        assert reset_data["resolved_style"]["font_size"] == 92

        # Verify reset ASS file
        ass_reset_res = await async_client.get(f"/api/v1/clips/{clip_id}/subtitles.ass")
        assert ass_reset_res.status_code == 200
        assert "92" in ass_reset_res.text
        assert "&H00FF00FF" not in ass_reset_res.text

    finally:
        delete_ass_file(clip_id)
        async with AsyncSessionLocal() as session:
            ev_db = await session.get(SubtitleEvent, ev_id)
            if ev_db:
                await session.delete(ev_db)
            tr_db = await session.get(SubtitleTrack, track_id)
            if tr_db:
                await session.delete(tr_db)
            c_db = await session.get(Clip, clip_id)
            if c_db:
                await session.delete(c_db)
            v_db = await session.get(Video, video_id)
            if v_db:
                await session.delete(v_db)
            await session.commit()
