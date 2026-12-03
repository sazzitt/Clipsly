"""Database entities for OAuth social accounts, rights verification, and publishing."""

from __future__ import annotations

from datetime import datetime
from typing import List, Optional
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.app.models.base import Base, TimestampMixin

DEFAULT_YOUTUBE_DISCLAIMER = (
    "Disclaimer: This clip contains commentary, educational discussion, and transformative "
    "highlights. All rights to underlying original footage, audio, and trademarks remain with "
    "their respective owners. Clipsly users remain responsible for verifying publishing rights, "
    "licenses, and third-party music or footage clearances before distribution."
)


class SocialAccount(Base, TimestampMixin):
    """Entity: social_accounts
    Connected YouTube or Instagram account using OAuth 2.0 encrypted tokens.
    Never stores account passwords.
    """

    __tablename__ = "social_accounts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    platform: Mapped[str] = mapped_column(String(24), nullable=False)  # youtube | instagram
    account_name: Mapped[str] = mapped_column(String(160), nullable=False)
    external_account_id: Mapped[str] = mapped_column(String(128), nullable=False)
    handle: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    account_type: Mapped[str] = mapped_column(String(32), nullable=False, default="CHANNEL")
    is_selected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")
    auto_publish_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="CONNECTED")  # CONNECTED | EXPIRED | DISCONNECTED | INELIGIBLE

    # Encrypted OAuth tokens (encrypted via token_crypto.encrypt_secret)
    encrypted_access_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    encrypted_refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    scopes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")

    # Channel / publishing defaults
    default_privacy: Mapped[str] = mapped_column(String(24), nullable=False, default="private")
    made_for_kids: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    default_category_id: Mapped[str] = mapped_column(String(16), nullable=False, default="22")
    description_template: Mapped[str] = mapped_column(Text, nullable=False, default="")
    mandatory_disclaimer: Mapped[str] = mapped_column(Text, nullable=False, default=DEFAULT_YOUTUBE_DISCLAIMER)
    disclaimer_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="1")

    # Explicit user consent for Instagram temporary HTTPS media exposure (never implicit)
    temp_media_host_consent: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    temp_media_base_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    platform_targets: Mapped[List["PublishPlatformTarget"]] = relationship(
        "PublishPlatformTarget",
        back_populates="social_account",
    )

    __table_args__ = (
        UniqueConstraint("platform", "external_account_id", name="uq_social_account_platform_ext"),
        Index("idx_social_accounts_platform", "platform"),
        Index("idx_social_accounts_status", "status"),
    )


class OAuthStateToken(Base):
    """Entity: oauth_state_tokens
    Short-lived PKCE/CSRF OAuth state tokens verified on callback.
    """

    __tablename__ = "oauth_state_tokens"

    state: Mapped[str] = mapped_column(String(128), primary_key=True)
    platform: Mapped[str] = mapped_column(String(24), nullable=False)
    code_verifier: Mapped[str] = mapped_column(String(128), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    frontend_origin: Mapped[Optional[str]] = mapped_column(String(256), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("idx_oauth_state_platform", "platform"),
    )


class ClipRightsReview(Base, TimestampMixin):
    """Entity: clip_rights_reviews
    Stores user-verified content rights checklist before automated social publishing.
    """

    __tablename__ = "clip_rights_reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    clip_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("clips.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    video_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("videos.id", ondelete="CASCADE"), nullable=False
    )
    source_ownership: Mapped[str] = mapped_column(
        String(32), nullable=False, default="UNKNOWN"
    )  # OWN_ORIGINAL | LICENSED_PERMISSION | THIRD_PARTY_COMMENTARY | UNKNOWN
    user_confirmed_rights: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    third_party_footage: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    third_party_music: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    attribution_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    license_notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    review_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="RIGHTS_UNKNOWN"
    )  # RIGHTS_CONFIRMED | REVIEW_REQUIRED | RIGHTS_UNKNOWN
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (
        Index("idx_clip_rights_clip_id", "clip_id"),
        Index("idx_clip_rights_status", "review_status"),
    )


class PublishJob(Base, TimestampMixin):
    """Entity: publish_jobs
    Persists queue, scheduling, rights snapshot, and multi-platform targets for a clip export.
    """

    __tablename__ = "publish_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    clip_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("clips.id", ondelete="CASCADE"), nullable=False
    )
    export_job_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("export_jobs.id", ondelete="SET NULL"), nullable=True
    )
    video_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("videos.id", ondelete="CASCADE"), nullable=False
    )
    batch_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("auto_clip_batches.id", ondelete="SET NULL"), nullable=True
    )
    overall_status: Mapped[str] = mapped_column(String(32), nullable=False, default="DRAFT")
    schedule_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="MANUAL")
    scheduled_for: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    rights_status_snapshot: Mapped[str] = mapped_column(String(32), nullable=False, default="RIGHTS_UNKNOWN")
    auto_triggered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, unique=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    targets: Mapped[List["PublishPlatformTarget"]] = relationship(
        "PublishPlatformTarget",
        back_populates="publish_job",
        cascade="all, delete-orphan",
        order_by="PublishPlatformTarget.platform",
    )

    __table_args__ = (
        Index("idx_publish_jobs_clip_id", "clip_id"),
        Index("idx_publish_jobs_status", "overall_status"),
        Index("idx_publish_jobs_scheduled_for", "scheduled_for"),
    )


class PublishPlatformTarget(Base, TimestampMixin):
    """Entity: publish_platform_targets
    Per-platform isolated publishing state, generated metadata, mandatory disclaimer, and result.
    """

    __tablename__ = "publish_platform_targets"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    publish_job_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("publish_jobs.id", ondelete="CASCADE"), nullable=False
    )
    social_account_id: Mapped[Optional[str]] = mapped_column(
        String(36), ForeignKey("social_accounts.id", ondelete="SET NULL"), nullable=True
    )
    platform: Mapped[str] = mapped_column(String(24), nullable=False)  # youtube | instagram
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="DRAFT")
    progress_percent: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    # AI metadata & disclaimer fields
    title: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    caption: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    hashtags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    category_id: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    privacy_status: Mapped[str] = mapped_column(String(24), nullable=False, default="private")
    made_for_kids: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    thumbnail_recommendation: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    disclaimer_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    disclaimer_attached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")

    # External platform response & temporary IG media tracking
    external_media_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    external_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    container_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    temp_hosted_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    temp_media_token: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    temp_media_expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    publish_job: Mapped["PublishJob"] = relationship("PublishJob", back_populates="targets")
    social_account: Mapped[Optional["SocialAccount"]] = relationship("SocialAccount", back_populates="platform_targets")

    __table_args__ = (
        UniqueConstraint("publish_job_id", "platform", name="uq_publish_job_platform"),
        CheckConstraint("progress_percent >= 0.0 AND progress_percent <= 100.0", name="chk_target_progress"),
        Index("idx_publish_targets_job_id", "publish_job_id"),
        Index("idx_publish_targets_status", "status"),
        Index("idx_publish_targets_platform", "platform"),
    )
