from datetime import datetime
from typing import List, Optional
import uuid

from sqlalchemy import Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.models.base import Base, TimestampMixin


class AutoClipBatch(Base, TimestampMixin):
    """Entity: auto_clip_batches
    Persists an AI Auto Clips end-to-end analysis & multi-clip batch generation workflow.
    """

    __tablename__ = "auto_clip_batches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    video_id: Mapped[str] = mapped_column(String(36), ForeignKey("videos.id", ondelete="CASCADE"), nullable=False)
    processing_job_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("processing_jobs.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="QUEUED")
    current_stage: Mapped[str] = mapped_column(String(64), nullable=False, default="Queued")
    progress_percent: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # User configuration with defaults
    desired_clip_count: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    clip_duration_preset: Mapped[str] = mapped_column(String(32), nullable=False, default="30-60")
    min_highlight_score: Mapped[float] = mapped_column(Float, nullable=False, default=50.0)
    conversion_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="BLUR_PAD")
    subtitle_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    subtitle_style_preset: Mapped[str] = mapped_column(String(64), nullable=False, default="KARAOKE_AMBER")
    subtitle_language: Mapped[str] = mapped_column(String(16), nullable=False, default="hinglish")
    auto_generate_clips: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    auto_publish: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    force_cpu: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    transcription_model: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    language: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)

    # Batch counters & lifecycle
    total_candidates: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    selected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_clips_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_clips_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Relationships
    items: Mapped[List["AutoClipBatchItem"]] = relationship(
        "AutoClipBatchItem",
        back_populates="batch",
        cascade="all, delete-orphan",
        order_by="AutoClipBatchItem.rank",
    )

    __table_args__ = (
        CheckConstraint("desired_clip_count >= 1 AND desired_clip_count <= 25", name="chk_batch_clip_count"),
        CheckConstraint("min_highlight_score >= 0.0 AND min_highlight_score <= 100.0", name="chk_batch_min_score"),
        CheckConstraint("progress_percent >= 0.0 AND progress_percent <= 100.0", name="chk_batch_progress"),
        Index("idx_auto_clip_batches_video_id", "video_id"),
        Index("idx_auto_clip_batches_status", "status"),
    )


class AutoClipBatchItem(Base, TimestampMixin):
    """Entity: auto_clip_batch_items
    Tracks per-candidate selection, framing override, subtitle status, and isolated clip generation status.
    """

    __tablename__ = "auto_clip_batch_items"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    batch_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auto_clip_batches.id", ondelete="CASCADE"), nullable=False
    )
    highlight_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("highlights.id", ondelete="SET NULL"), nullable=True
    )
    clip_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("clips.id", ondelete="SET NULL"), nullable=True
    )
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    is_selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    conversion_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="BLUR_PAD")
    subtitle_preset: Mapped[str] = mapped_column(String(64), nullable=False, default="KARAOKE_AMBER")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    subtitle_status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Relationships
    batch: Mapped["AutoClipBatch"] = relationship("AutoClipBatch", back_populates="items")

    __table_args__ = (
        CheckConstraint("rank >= 1", name="chk_batch_item_rank"),
        Index("idx_batch_items_batch_id", "batch_id"),
        Index("idx_batch_items_highlight_id", "highlight_id"),
        Index("idx_batch_items_status", "batch_id", "status"),
    )
