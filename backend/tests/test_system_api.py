import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_system_info_endpoint(async_client: AsyncClient):
    """Verifies that GET /api/v1/system/info returns accurate platform and software metadata."""
    response = await async_client.get("/api/v1/system/info")
    assert response.status_code == 200
    data = response.json()
    assert "os" in data
    assert "cpu" in data
    assert "gpu" in data
    assert "python_version" in data
    assert "ffmpeg_version" in data


@pytest.mark.asyncio
async def test_system_hardware_endpoint(async_client: AsyncClient):
    """Verifies that GET /api/v1/system/hardware returns real-time hardware telemetry."""
    response = await async_client.get("/api/v1/system/hardware")
    assert response.status_code == 200
    data = response.json()
    assert "ssd_free_space_gb" in data
    assert "system_ram_total_gb" in data
    assert data["ssd_free_space_gb"] > 0
    # On this laptop, RTX 3050 should report VRAM or None if not queried
    assert "gpu_vram_total_mb" in data


@pytest.mark.asyncio
async def test_system_settings_get_and_patch(async_client: AsyncClient):
    """Verifies retrieval and dynamic updating of system settings."""
    # 1. GET settings
    get_res = await async_client.get("/api/v1/system/settings")
    assert get_res.status_code == 200
    data = get_res.json()
    assert "settings" in data
    assert isinstance(data["settings"], dict)
    assert len(data["settings"]) > 0

    # 2. PATCH an existing setting (e.g. transcription.default_model)
    patch_res = await async_client.patch(
        "/api/v1/system/settings",
        json={"key": "transcription.default_model", "value": "small"}
    )
    assert patch_res.status_code == 200
    res_data = patch_res.json()
    assert res_data["success"] is True
    assert res_data["setting"]["key"] == "transcription.default_model"
    assert res_data["setting"]["value"] == "small"


@pytest.mark.asyncio
async def test_system_hardware_and_health_nvenc_runtime_accuracy(async_client: AsyncClient, monkeypatch):
    """Distinguishes FFmpeg encoder listing from actual runtime NVENC init & libx264 CPU fallback."""
    from backend.app.services import system as sys_svc
    from backend.app.services.clip_generation import nvenc as nvenc_mod

    monkeypatch.setattr(sys_svc, "check_nvenc_available", lambda: True)
    try:
        # Case A: FFmpeg binary compiles h264_nvenc, but runtime driver init fails -> CPU libx264 active
        nvenc_mod.set_nvenc_availability_for_testing(False)
        nvenc_mod._NVENC_UNAVAILABLE_REASON = "Driver does not support the required nvenc API version."

        hw_res = await async_client.get("/api/v1/system/hardware")
        assert hw_res.status_code == 200
        hw = hw_res.json()
        assert hw["nvenc_encoder_present"] is True
        assert hw["nvenc_runtime_available"] is False
        assert hw["selected_video_encoder"] == "libx264"
        assert "Driver does not support" in (hw["nvenc_fallback_reason"] or "")

        health_res = await async_client.get("/api/v1/system/health")
        assert health_res.status_code == 200
        hl = health_res.json()
        assert hl["nvenc_available"] is False
        assert hl["nvenc_encoder_present"] is True
        assert hl["nvenc_runtime_available"] is False
        assert hl["selected_video_encoder"] == "libx264"

        # Case B: Runtime NVENC init verified -> h264_nvenc selected
        nvenc_mod.set_nvenc_availability_for_testing(True)
        hw_gpu = (await async_client.get("/api/v1/system/hardware")).json()
        assert hw_gpu["nvenc_encoder_present"] is True
        assert hw_gpu["nvenc_runtime_available"] is True
        assert hw_gpu["selected_video_encoder"] == "h264_nvenc"
        assert hw_gpu["nvenc_fallback_reason"] is None

        hl_gpu = (await async_client.get("/api/v1/system/health")).json()
        assert hl_gpu["nvenc_available"] is True
        assert hl_gpu["selected_video_encoder"] == "h264_nvenc"
    finally:
        nvenc_mod.set_nvenc_availability_for_testing(None)
