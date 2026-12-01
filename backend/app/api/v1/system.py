from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.dependencies import get_database
from backend.app.core.config import settings
from backend.app.core.database import check_db_connection
from backend.app.schemas.dashboard import DashboardSummaryResponse
from backend.app.schemas.system import (
    SettingUpdateRequest,
    SettingsListResponse,
    SystemHardwareTelemetry,
    SystemHealthResponse,
    SystemInfoResponse,
)
from backend.app.services.system import (
    check_cuda_available,
    get_all_settings,
    get_dashboard_summary,
    get_encoder_runtime_status,
    get_runtime_hardware_telemetry,
    get_system_info,
    get_uptime_seconds,
    set_setting,
)

router = APIRouter(prefix="/system", tags=["System"])


@router.get(
    "/health",
    response_model=SystemHealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Application Health Check",
    description="Verifies backend availability, SQLite WAL database connectivity, and runtime hardware acceleration status."
)
async def get_system_health() -> SystemHealthResponse:
    """Returns the operational status of the backend, database, and runtime encoders."""
    db_ok = await check_db_connection()
    cuda_ok = check_cuda_available()
    enc_status = await get_encoder_runtime_status()

    health_status = "healthy" if db_ok else "degraded"

    return SystemHealthResponse(
        status=health_status,
        version=settings.VERSION,
        database_connected=db_ok,
        cuda_available=cuda_ok,
        nvenc_available=enc_status["nvenc_runtime_available"],
        nvenc_encoder_present=enc_status["nvenc_encoder_present"],
        nvenc_runtime_available=enc_status["nvenc_runtime_available"],
        selected_video_encoder=enc_status["selected_video_encoder"],
        nvenc_fallback_reason=enc_status["nvenc_fallback_reason"],
        active_jobs_count=0,
        uptime_seconds=get_uptime_seconds(),
    )


@router.get(
    "/info",
    response_model=SystemInfoResponse,
    status_code=status.HTTP_200_OK,
    summary="Host System Information",
    description="Returns platform operating system, processor, GPU hardware, and FFmpeg version specifications."
)
async def get_system_information() -> SystemInfoResponse:
    """Returns host specifications and detected software runtime versions."""
    return get_system_info()


@router.get(
    "/hardware",
    response_model=SystemHardwareTelemetry,
    status_code=status.HTTP_200_OK,
    summary="Hardware Telemetry Diagnostics",
    description="Real-time GPU VRAM, compute utilization, physical RAM, SSD storage, and verified encoder compatibility."
)
async def get_system_hardware() -> SystemHardwareTelemetry:
    """Returns real-time telemetry and verified NVENC runtime compatibility."""
    return await get_runtime_hardware_telemetry()


@router.get(
    "/settings",
    response_model=SettingsListResponse,
    status_code=status.HTTP_200_OK,
    summary="Application Settings",
    description="Retrieves all user and pipeline preferences from application_settings."
)
async def get_application_settings(
    db: AsyncSession = Depends(get_database)
) -> SettingsListResponse:
    """Returns current key-value preferences stored in the database."""
    settings_dict = await get_all_settings(db)
    return SettingsListResponse(settings=settings_dict)


@router.patch(
    "/settings",
    status_code=status.HTTP_200_OK,
    summary="Update Application Setting",
    description="Updates or sets an individual key-value preference."
)
async def update_application_setting(
    payload: SettingUpdateRequest,
    db: AsyncSession = Depends(get_database)
):
    """Updates a single setting key and persists the change to SQLite."""
    res = await set_setting(
        session=db,
        key=payload.key,
        value=payload.value,
        category=payload.category or "GENERAL",
        description=payload.description
    )
    return {"success": True, "setting": res}


@router.get(
    "/dashboard",
    response_model=DashboardSummaryResponse,
    status_code=status.HTTP_200_OK,
    summary="Workstation Dashboard Summary",
    description="Consolidated operational summary returning live counts, hardware telemetry, storage diagnostics, recent videos, and recent jobs."
)
async def get_system_dashboard_summary(
    db: AsyncSession = Depends(get_database)
) -> DashboardSummaryResponse:
    """Returns consolidated live dashboard summary data."""
    return await get_dashboard_summary(db)
