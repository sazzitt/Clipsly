from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


class NormalizedWord(BaseModel):
    """Canonical representation of a word-level timing token."""
    text: str
    start_ms: int
    end_ms: int
    confidence: Optional[float] = None

    model_config = ConfigDict(extra="ignore")

    @field_validator("text")
    @classmethod
    def validate_text(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("Word text cannot be empty or whitespace only.")
        return s

    @field_validator("start_ms")
    @classmethod
    def validate_start_ms(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"start_ms must be non-negative, got {v}")
        return v

    @field_validator("end_ms")
    @classmethod
    def validate_end_ms(cls, v: int) -> int:
        if v < 0:
            raise ValueError(f"end_ms must be non-negative, got {v}")
        return v


class CaptionEventData(BaseModel):
    """In-memory representation of a line-level caption event grouping words."""
    sequence_index: int = Field(ge=0)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    text: str
    original_text: Optional[str] = None
    words: List[NormalizedWord]
    style_name: str = "Default"
    is_modified: bool = False
    needs_review: bool = False
    review_reason: Optional[str] = None

    model_config = ConfigDict(extra="ignore")

    @field_validator("end_ms")
    @classmethod
    def validate_timing(cls, v: int, info) -> int:
        start = info.data.get("start_ms", 0)
        if v <= start:
            raise ValueError(f"end_ms ({v}) must be strictly greater than start_ms ({start})")
        return v


# --- API Request and Response Schemas ---

class SubtitleGenerateRequest(BaseModel):
    """Request payload to generate a subtitle track for a clip."""
    preset_name: str = Field(default="KARAOKE_AMBER", max_length=64)
    language: Optional[str] = Field(
        default=None,
        max_length=32,
        description="Subtitle output language: 'hinglish' (default), 'english', 'hindi', or 'auto'.",
    )
    max_words_per_line: int = Field(default=4, ge=1, le=10)
    max_chars_per_line: int = Field(default=28, ge=10, le=80)
    force_realign: bool = False


class SubtitleEventResponse(BaseModel):
    """Serialized caption event for client API responses."""
    id: str
    sequence_index: int
    start_ms: int
    end_ms: int
    text: str
    original_text: Optional[str] = None
    words: List[NormalizedWord]
    style_name: str
    is_modified: bool
    needs_review: bool = False
    review_reason: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class SubtitleTrackResponse(BaseModel):
    """Serialized subtitle track header with nested events."""
    id: str
    clip_id: str
    transcript_id: Optional[str] = None
    preset_name: str
    is_enabled: bool
    is_active: bool
    language: str
    source_language: Optional[str] = None
    needs_review_count: int = 0
    ass_file_path: Optional[str] = None
    compile_status: str
    custom_style_overrides: Optional[Dict[str, Any]] = None
    event_count: int
    events: Optional[List[SubtitleEventResponse]] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SubtitleEventCreateRequest(BaseModel):
    """Request payload to create a new subtitle event."""
    start_ms: int = Field(..., ge=0, description="Start timestamp relative to clip (ms)")
    end_ms: int = Field(..., gt=0, description="End timestamp relative to clip (ms)")
    text: str = Field(..., min_length=1, max_length=500, description="Dialogue text")
    style_name: str = Field(default="Default", max_length=64)
    words: Optional[List[NormalizedWord]] = None


class SubtitleEventUpdateRequest(BaseModel):
    """Request payload to update an existing subtitle event."""
    text: Optional[str] = Field(None, min_length=1, max_length=500)
    start_ms: Optional[int] = Field(None, ge=0)
    end_ms: Optional[int] = Field(None, gt=0)
    style_name: Optional[str] = Field(None, max_length=64)
    words: Optional[List[NormalizedWord]] = None
    needs_review: Optional[bool] = None


class SubtitleEventSplitRequest(BaseModel):
    """Request payload to split an existing subtitle event at a timestamp."""
    split_ms: int = Field(..., ge=0, description="Timestamp in ms where split occurs")
    first_part_text: Optional[str] = Field(None, min_length=1, max_length=500)
    second_part_text: Optional[str] = Field(None, min_length=1, max_length=500)


class SubtitleEventsMergeRequest(BaseModel):
    """Request payload to merge two or more adjacent subtitle events."""
    event_ids: List[str] = Field(..., min_length=2, description="List of 2+ event UUIDs to merge")


class SubtitleEventBatchItem(BaseModel):
    """Single event item in a batch update payload."""
    id: str
    sequence_index: Optional[int] = None
    start_ms: int = Field(..., ge=0)
    end_ms: int = Field(..., gt=0)
    text: str = Field(..., min_length=1, max_length=500)
    style_name: Optional[str] = "Default"
    words: Optional[List[NormalizedWord]] = None
    needs_review: Optional[bool] = None


class SubtitleEventsBatchUpdateRequest(BaseModel):
    """Request payload to batch update or reconcile subtitle events."""
    events: List[SubtitleEventBatchItem] = Field(default_factory=list)
    replace_all: bool = Field(
        default=False,
        description="If true, reconciles the full track (creates new IDs, updates existing, deletes omitted)."
    )

