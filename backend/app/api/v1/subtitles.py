"""Subtitles API Endpoints: Styling Presets and Font Management.

Provides global endpoints to:
1. List all 6 built-in subtitle visual presets.
2. Retrieve preset details by identifier.
3. List available local system and curated subtitle fonts.
4. Validate requested font family with deterministic fallback resolution.
"""

from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field

from backend.app.core.exceptions import NotFoundError, ValidationError
from backend.app.services.subtitles.font_manager import (
    FontMetadata,
    FontValidationResult,
    font_manager,
)
from backend.app.services.subtitles.presets import (
    DEFAULT_PRESET_ID,
    get_preset,
    list_presets,
)

router = APIRouter(prefix="/subtitles", tags=["Subtitles"])


class FontValidateRequest(BaseModel):
    """Payload to validate font family availability."""
    font_family: str = Field(..., min_length=1, max_length=100)


class PresetListResponse(BaseModel):
    """Response containing available subtitle styling presets."""
    presets: List[Dict[str, Any]]
    default_preset: str = DEFAULT_PRESET_ID
    total: int


class FontListResponse(BaseModel):
    """Response containing available system and curated subtitle fonts."""
    fonts: List[FontMetadata]
    total: int


@router.get(
    "/presets",
    response_model=PresetListResponse,
    status_code=status.HTTP_200_OK,
    summary="List Subtitle Presets",
    description="Returns the six professionally designed subtitle styling presets for 1080x1920 video.",
)
async def get_subtitle_presets() -> PresetListResponse:
    """Retrieves all built-in subtitle styling presets."""
    presets = list_presets()
    preset_dicts = [p.to_api_dict() for p in presets]
    return PresetListResponse(
        presets=preset_dicts,
        default_preset=DEFAULT_PRESET_ID,
        total=len(presets),
    )


@router.get(
    "/presets/{preset_id}",
    response_model=Dict[str, Any],
    status_code=status.HTTP_200_OK,
    summary="Get Subtitle Preset",
    description="Retrieves visual properties of a specific built-in subtitle preset.",
)
async def get_subtitle_preset(preset_id: str) -> Dict[str, Any]:
    """Retrieves single preset by case-insensitive identifier."""
    preset = get_preset(preset_id)
    if not preset:
        raise NotFoundError(
            f"Subtitle preset '{preset_id}' not found. Available presets: MINIMAL, MODERN, BOLD, KARAOKE_AMBER, PODCAST, CINEMATIC."
        )
    return preset.to_api_dict()


@router.get(
    "/fonts",
    response_model=FontListResponse,
    status_code=status.HTTP_200_OK,
    summary="List Available Fonts",
    description="Discovers and returns installed system and curated subtitle fonts without exposing host paths.",
)
async def list_available_fonts(
    refresh: bool = Query(False, description="Whether to invalidate cache and re-scan system fonts"),
) -> FontListResponse:
    """Returns local system fonts with availability indicators."""
    if refresh:
        font_manager.refresh_font_cache()
    fonts = font_manager.get_available_fonts()
    return FontListResponse(fonts=fonts, total=len(fonts))


@router.post(
    "/fonts/validate",
    response_model=FontValidationResult,
    status_code=status.HTTP_200_OK,
    summary="Validate Font Family",
    description="Validates font availability on Windows and resolves the effective font fallback.",
)
async def validate_font_family(payload: FontValidateRequest) -> FontValidationResult:
    """Validates requested font and resolves fallback."""
    family = payload.font_family.strip()
    if not family:
        raise ValidationError("font_family cannot be empty or whitespace only.")
    return font_manager.validate_font(family)
