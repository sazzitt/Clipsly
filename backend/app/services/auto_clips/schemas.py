from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field

from backend.app.services.highlight_detection.schemas import DetectionConfig
from backend.app.services.subtitles.presets import DEFAULT_PRESET_ID


VALID_DURATION_PRESETS = {"15-30", "30-60", "60-90", "all"}


class AiAutoClipRunRequest(BaseModel):
    """Configuration payload for starting an end-to-end AI Auto Clips batch workflow."""

    desired_clip_count: int = Field(default=5, ge=1, le=25, description="Target number of top clips to select")
    clip_duration_preset: str = Field(
        default="30-60",
        description="Preferred clip length window: '15-30', '30-60', '60-90', or 'all'",
    )
    min_duration_seconds: Optional[float] = Field(default=None, ge=10.0, le=180.0)
    max_duration_seconds: Optional[float] = Field(default=None, ge=10.0, le=180.0)
    min_highlight_score: float = Field(default=50.0, ge=0.0, le=100.0)
    conversion_mode: str = Field(default="BLUR_PAD", description="BLUR_PAD, CROP_CENTER, or FIT_LETTERBOX")
    subtitle_enabled: bool = Field(default=True, description="Automatically generate clip subtitles")
    subtitle_preset: str = Field(default=DEFAULT_PRESET_ID, description="Subtitle visual preset identifier")
    subtitle_language: Optional[str] = Field(
        default=None,
        description="Subtitle output language ('hinglish' default, 'english', 'hindi', 'auto')",
    )
    auto_generate_clips: bool = Field(
        default=True,
        description="When true, automatically renders top candidates into vertical clips + subtitles; when false, stops at candidates ready for manual selection",
    )
    auto_publish: Optional[bool] = Field(
        default=None,
        description="When true (or enabled in global publishing settings), automatically prepares burned MP4s & publishing queue/uploads respecting rights review",
    )
    force_cpu: bool = Field(default=False, description="Force CPU libx264 for clip generation")
    force_redetect: bool = Field(default=True, description="Re-score transcript candidates using these batch settings")
    force_retranscribe: bool = Field(default=False, description="Re-run Whisper transcription even if transcript exists")
    model_name: Optional[str] = Field(default=None, description="Optional Whisper model override")
    language: Optional[str] = Field(default=None, description="Optional language code override")


class AiAutoClipItemPatchRequest(BaseModel):
    """Per-candidate selection or framing override update."""

    is_selected: Optional[bool] = None
    conversion_mode: Optional[str] = None
    subtitle_preset: Optional[str] = None


class AiAutoClipBatchActionRequest(BaseModel):
    """Optional overrides when generating/retrying selected batch candidates."""

    conversion_mode: Optional[str] = None
    subtitle_enabled: Optional[bool] = None
    subtitle_preset: Optional[str] = None
    subtitle_language: Optional[str] = None
    force_cpu: Optional[bool] = None


class AiAutoClipItemResponse(BaseModel):
    """Serialized candidate clip item within an AI Auto Clips batch."""

    id: str
    batch_id: str
    highlight_id: Optional[str] = None
    clip_id: Optional[str] = None
    rank: int
    is_selected: bool
    conversion_mode: str
    subtitle_preset: str
    status: str
    subtitle_status: str
    error_message: Optional[str] = None
    start_ms: Optional[int] = None
    end_ms: Optional[int] = None
    duration_ms: Optional[int] = None
    composite_score: Optional[float] = None
    hook_sentence: Optional[str] = None
    transcript_excerpt: Optional[str] = None
    explanation: Optional[str] = None
    category: Optional[str] = None
    clip: Optional[Dict[str, Any]] = None
    completed_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class AiAutoClipBatchResponse(BaseModel):
    """Serialized AI Auto Clips batch workflow record with ranked items."""

    id: str
    video_id: str
    processing_job_id: Optional[str] = None
    status: str
    current_stage: str
    progress_percent: float
    desired_clip_count: int
    clip_duration_preset: str
    min_highlight_score: float
    conversion_mode: str
    subtitle_enabled: bool
    subtitle_style_preset: str
    subtitle_language: str = "hinglish"
    auto_generate_clips: bool
    auto_publish: bool = False
    force_cpu: bool
    transcription_model: Optional[str] = None
    language: Optional[str] = None
    total_candidates: int
    selected_count: int
    completed_clips_count: int
    failed_clips_count: int
    error_message: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    items: List[AiAutoClipItemResponse] = Field(default_factory=list)


def resolve_detection_config(
    desired_clip_count: int,
    clip_duration_preset: str,
    min_highlight_score: float,
    min_duration_seconds: Optional[float] = None,
    max_duration_seconds: Optional[float] = None,
    force_redetect: bool = True,
) -> DetectionConfig:
    """Builds a validated DetectionConfig aligned with AI Auto Clips user defaults/preferences."""
    preset = (clip_duration_preset or "30-60").strip().lower()
    if preset == "all":
        presets = ["15-30", "30-60", "60-90"]
        eff_min = float(min_duration_seconds) if min_duration_seconds is not None else 15.0
        eff_max = float(max_duration_seconds) if max_duration_seconds is not None else 90.0
    elif preset in {"15-30", "30-60", "60-90"}:
        low_str, high_str = preset.split("-")
        presets = [preset]
        eff_min = float(min_duration_seconds) if min_duration_seconds is not None else float(low_str)
        eff_max = float(max_duration_seconds) if max_duration_seconds is not None else float(high_str)
    else:
        presets = ["30-60"]
        eff_min = float(min_duration_seconds) if min_duration_seconds is not None else 15.0
        eff_max = float(max_duration_seconds) if max_duration_seconds is not None else 90.0

    # Retain up to 2x desired candidates (max 50) so the user can review & swap alternates cleanly
    candidate_pool_limit = min(50, max(desired_clip_count + 5, desired_clip_count * 2))

    return DetectionConfig(
        target_duration_presets=presets,
        min_duration_seconds=eff_min,
        max_duration_seconds=eff_max,
        min_score=float(min_highlight_score),
        max_results=candidate_pool_limit,
        force_redetect=force_redetect,
    )
