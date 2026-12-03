"""Core publishing orchestration: preparation, rights enforcement, isolated execution, and recovery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.core.database import AsyncSessionLocal
from backend.app.core.exceptions import ConflictError, NotFoundError, ValidationError
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.highlight import Highlight
from backend.app.models.processing_job import ProcessingJob
from backend.app.models.publishing import (
    DEFAULT_YOUTUBE_DISCLAIMER,
    ClipRightsReview,
    PublishJob,
    PublishPlatformTarget,
    SocialAccount,
)
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.transcript import Transcript
from backend.app.models.transcript_segment import TranscriptSegment
from backend.app.services.publishing.config_service import (
    enforce_mandatory_disclaimer,
    get_publishing_config,
)
from backend.app.services.publishing.instagram_publisher import publish_target_to_instagram
from backend.app.services.publishing.metadata_generator import generate_social_metadata_for_clip
from backend.app.services.publishing.oauth_service import get_selected_account
from backend.app.services.publishing.rights_service import RIGHTS_CONFIRMED, RIGHTS_UNKNOWN
from backend.app.services.publishing.token_crypto import redact_secrets
from backend.app.services.publishing.youtube_publisher import publish_target_to_youtube
from backend.app.services.subtitles.burn_service import (
    JOB_TYPE_SUBTITLE_BURN_IN,
    build_safe_export_paths,
    execute_subtitle_burn_in,
    resolve_export_disk_path,
    select_burn_in_encoder,
    validate_burn_in_prerequisites,
)

logger = logging.getLogger("clipsly.publishing.orchestrator")

TERMINAL_PUBLISH_STATUSES = {"PUBLISHED", "FAILED", "CANCELLED"}
ACTIVE_PUBLISH_JOB_IDS: set[str] = set()
CANCELLED_PUBLISH_JOB_IDS: set[str] = set()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_json_list(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(x) for x in val]
    except Exception:
        pass
    return []


def compute_overall_publish_status(targets: List[PublishPlatformTarget], current_job_status: str = "DRAFT") -> str:
    if not targets:
        return current_job_status
    statuses = [t.status for t in targets]
    if current_job_status == "CANCELLED" or all(s == "CANCELLED" for s in statuses):
        return "CANCELLED"
    if any(s == "UPLOADING" for s in statuses):
        return "UPLOADING"
    if all(s == "PUBLISHED" for s in statuses):
        return "PUBLISHED"
    if any(s == "SCHEDULED" for s in statuses):
        return "SCHEDULED"
    if any(s == "REVIEW_REQUIRED" for s in statuses):
        return "REVIEW_REQUIRED"
    if any(s == "READY" for s in statuses):
        return "READY"
    if any(s == "FAILED" for s in statuses):
        return "FAILED"
    return "DRAFT"


def serialize_publish_target(target: PublishPlatformTarget, account: Optional[SocialAccount] = None) -> Dict[str, Any]:
    return {
        "id": target.id,
        "publish_job_id": target.publish_job_id,
        "social_account_id": target.social_account_id,
        "platform": target.platform,
        "account_name": account.account_name if account else None,
        "account_handle": account.handle if account else None,
        "account_type": account.account_type if account else None,
        "account_status": account.status if account else None,
        "temp_media_host_consent": bool(account.temp_media_host_consent) if account else False,
        "status": target.status,
        "progress_percent": target.progress_percent,
        "title": target.title,
        "caption": target.caption,
        "description": target.description,
        "hashtags": _parse_json_list(target.hashtags_json),
        "tags": _parse_json_list(target.tags_json),
        "category_id": target.category_id,
        "privacy_status": target.privacy_status,
        "made_for_kids": target.made_for_kids,
        "thumbnail_recommendation": target.thumbnail_recommendation,
        "disclaimer_text": target.disclaimer_text,
        "disclaimer_attached": target.disclaimer_attached,
        "external_media_id": target.external_media_id,
        "external_url": target.external_url,
        "container_id": target.container_id,
        "error_message": redact_secrets(target.error_message) if target.error_message else None,
        "attempt_count": target.attempt_count,
        "published_at": target.published_at.isoformat() if target.published_at else None,
        "created_at": target.created_at.isoformat() if target.created_at else None,
        "updated_at": target.updated_at.isoformat() if target.updated_at else None,
    }


def serialize_publish_job(
    job: PublishJob,
    clip: Optional[Clip] = None,
    account_map: Optional[Dict[str, SocialAccount]] = None,
) -> Dict[str, Any]:
    acc_map = account_map or {}
    targets = list(job.targets or [])
    return {
        "id": job.id,
        "clip_id": job.clip_id,
        "clip_title": clip.title if clip else None,
        "export_job_id": job.export_job_id,
        "video_id": job.video_id,
        "batch_id": job.batch_id,
        "overall_status": job.overall_status,
        "schedule_mode": job.schedule_mode,
        "scheduled_for": job.scheduled_for.isoformat() if job.scheduled_for else None,
        "rights_status_snapshot": job.rights_status_snapshot,
        "auto_triggered": job.auto_triggered,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "completed_at": job.completed_at.isoformat() if job.completed_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
        "targets": [
            serialize_publish_target(t, acc_map.get(t.social_account_id or ""))
            for t in targets
        ],
    }


async def _load_clip_context(db: AsyncSession, clip_id: str) -> Tuple[Clip, Optional[SubtitleTrack], Optional[Highlight], str]:
    clip = await db.get(Clip, clip_id)
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    track = (
        await db.execute(
            select(SubtitleTrack)
            .options(selectinload(SubtitleTrack.events))
            .where(SubtitleTrack.clip_id == clip_id)
            .order_by(SubtitleTrack.is_active.desc(), SubtitleTrack.updated_at.desc())
        )
    ).scalars().first()

    highlight = await db.get(Highlight, clip.highlight_id) if clip.highlight_id else None

    transcript_excerpt = ""
    tx = (
        await db.execute(
            select(Transcript)
            .where(Transcript.video_id == clip.video_id, Transcript.status == "COMPLETED")
            .order_by(Transcript.is_active.desc(), Transcript.created_at.desc())
        )
    ).scalars().first()
    if tx:
        segs = (
            await db.execute(
                select(TranscriptSegment)
                .where(
                    TranscriptSegment.transcript_id == tx.id,
                    TranscriptSegment.end_ms >= clip.start_ms,
                    TranscriptSegment.start_ms <= clip.end_ms,
                )
                .order_by(TranscriptSegment.start_ms.asc())
            )
        ).scalars().all()
        transcript_excerpt = " ".join((s.text or "").strip() for s in segs if (s.text or "").strip())

    return clip, track, highlight, transcript_excerpt


async def render_burn_in_inline_for_clip(
    db: AsyncSession,
    clip_id: str,
    force_cpu: bool = False,
) -> ExportJob:
    """Renders or reuses a verified burned MP4 ExportJob cleanly inside an active batch."""
    latest_export = (
        await db.execute(
            select(ExportJob)
            .where(ExportJob.clip_id == clip_id, ExportJob.status == "COMPLETED")
            .order_by(ExportJob.completed_at.desc(), ExportJob.created_at.desc())
        )
    ).scalars().first()
    if latest_export:
        disk_path = resolve_export_disk_path(latest_export.output_path)
        if disk_path and disk_path.exists() and disk_path.stat().st_size > 0:
            return latest_export

    prereq = await validate_burn_in_prerequisites(clip_id, db)
    target_fps = prereq.source_probe.fps or prereq.clip.fps or 30.0
    selected_encoder, _ = await select_burn_in_encoder(target_fps=target_fps, force_cpu=force_cpu)

    export_id = str(uuid.uuid4())
    proc_job_id = str(uuid.uuid4())
    output_filename, relative_output_path, final_path, temp_path = build_safe_export_paths(
        clip_id=prereq.clip.id,
        clip_title=prereq.clip.title,
        export_id=export_id,
        source_path=prereq.source_path,
    )

    export_job = ExportJob(
        id=export_id,
        clip_id=prereq.clip.id,
        video_id=prereq.clip.video_id,
        output_filename=output_filename,
        output_path=relative_output_path,
        resolution=f"{prereq.source_probe.width}x{prereq.source_probe.height}",
        fps=target_fps,
        encoder=selected_encoder,
        status="QUEUED",
        progress_percent=0.0,
    )
    proc_job = ProcessingJob(
        id=proc_job_id,
        video_id=prereq.clip.video_id,
        job_type=JOB_TYPE_SUBTITLE_BURN_IN,
        status="QUEUED",
        progress_percent=0.0,
        current_step=f"Inline burn-in for publishing ({export_id[:8]})",
    )
    db.add(export_job)
    db.add(proc_job)
    await db.commit()

    await execute_subtitle_burn_in(
        proc_job_id=proc_job_id,
        export_id=export_id,
        clip_id=prereq.clip.id,
        source_path_str=str(prereq.source_path),
        ass_path_str=str(prereq.ass_path),
        final_path_str=str(final_path),
        temp_path_str=str(temp_path),
        force_cpu=force_cpu,
    )

    # Refresh from database bypassing session identity cache since execute_subtitle_burn_in commits via its own session
    await db.refresh(export_job)
    if export_job.status != "COMPLETED":
        raise ValidationError(
            export_job.error_message or "Subtitle burn-in export did not complete cleanly."
        )
    return export_job


async def prepare_publish_job(
    db: AsyncSession,
    *,
    clip_id: str,
    platforms: Optional[List[str]] = None,
    export_job_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    schedule_mode: str = "MANUAL",
    scheduled_for: Optional[datetime] = None,
    auto_triggered: bool = False,
    idempotency_key: Optional[str] = None,
    ensure_export: bool = False,
    force_cpu: bool = False,
) -> PublishJob:
    """Creates a persistent PublishJob with context-grounded metadata, disclaimers, and rights gate."""
    if idempotency_key:
        existing = (
            await db.execute(
                select(PublishJob)
                .options(selectinload(PublishJob.targets))
                .where(PublishJob.idempotency_key == idempotency_key)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing

    clip, track, highlight, transcript_excerpt = await _load_clip_context(db, clip_id)
    config = await get_publishing_config(db)

    chosen_platforms = [p.strip().lower() for p in (platforms or []) if p and p.strip()]
    if not chosen_platforms:
        if config.get("youtube_enabled", True):
            chosen_platforms.append("youtube")
        if config.get("instagram_enabled", True):
            chosen_platforms.append("instagram")
    chosen_platforms = list(dict.fromkeys(p for p in chosen_platforms if p in {"youtube", "instagram"}))
    if not chosen_platforms:
        raise ValidationError("At least one valid target platform (youtube or instagram) must be selected.")

    resolved_export_id = export_job_id
    if not resolved_export_id:
        latest_exp = (
            await db.execute(
                select(ExportJob)
                .where(ExportJob.clip_id == clip_id, ExportJob.status == "COMPLETED")
                .order_by(ExportJob.completed_at.desc(), ExportJob.created_at.desc())
            )
        ).scalars().first()
        if latest_exp:
            resolved_export_id = latest_exp.id
        elif ensure_export:
            rendered = await render_burn_in_inline_for_clip(db, clip_id, force_cpu=force_cpu)
            resolved_export_id = rendered.id

    rights_row = (
        await db.execute(select(ClipRightsReview).where(ClipRightsReview.clip_id == clip_id))
    ).scalar_one_or_none()
    rights_status = rights_row.review_status if rights_row else RIGHTS_UNKNOWN
    rights_ok = bool(rights_row and rights_row.review_status == RIGHTS_CONFIRMED and rights_row.user_confirmed_rights)

    mode = (schedule_mode or "MANUAL").strip().upper()
    if mode not in {"MANUAL", "IMMEDIATE", "SCHEDULED"}:
        raise ValidationError("schedule_mode must be MANUAL, IMMEDIATE, or SCHEDULED.")

    sched_dt = _as_aware_utc(scheduled_for)
    if mode == "SCHEDULED" and (sched_dt is None or sched_dt <= _utcnow()):
        raise ValidationError("scheduled_for must be a valid future UTC timestamp when schedule_mode is SCHEDULED.")

    if not rights_ok:
        initial_status = "REVIEW_REQUIRED"
    elif mode == "IMMEDIATE":
        initial_status = "READY"
    elif mode == "SCHEDULED":
        initial_status = "SCHEDULED"
    else:
        initial_status = "DRAFT"

    yt_account = await get_selected_account(db, "youtube") if "youtube" in chosen_platforms else None
    ig_account = await get_selected_account(db, "instagram") if "instagram" in chosen_platforms else None

    template = (yt_account.description_template if yt_account and yt_account.description_template else config.get("channel_description_template", ""))
    disclaimer = (yt_account.mandatory_disclaimer if yt_account and yt_account.mandatory_disclaimer else config.get("mandatory_disclaimer", DEFAULT_YOUTUBE_DISCLAIMER))
    disc_req = bool(yt_account.disclaimer_required if yt_account else config.get("disclaimer_required", True))
    default_cat = yt_account.default_category_id if yt_account else "22"

    generated = generate_social_metadata_for_clip(
        clip=clip,
        subtitle_track=track,
        highlight=highlight,
        transcript_excerpt=transcript_excerpt,
        description_template=template,
        mandatory_disclaimer=disclaimer,
        disclaimer_required=disc_req,
        default_category_id=default_cat,
    )

    job = PublishJob(
        clip_id=clip.id,
        export_job_id=resolved_export_id,
        video_id=clip.video_id,
        batch_id=batch_id,
        overall_status=initial_status,
        schedule_mode=mode,
        scheduled_for=sched_dt if mode == "SCHEDULED" else None,
        rights_status_snapshot=rights_status,
        auto_triggered=auto_triggered,
        idempotency_key=idempotency_key,
    )
    db.add(job)
    await db.flush()

    for plat in chosen_platforms:
        if plat == "youtube":
            meta = generated["youtube"]
            target = PublishPlatformTarget(
                publish_job_id=job.id,
                social_account_id=yt_account.id if yt_account else None,
                platform="youtube",
                status=initial_status,
                progress_percent=0.0,
                title=meta["title"][:100],
                description=meta["description"],
                hashtags_json=json.dumps(meta["hashtags"]),
                tags_json=json.dumps(meta["tags"]),
                category_id=meta["category_id"],
                privacy_status=(yt_account.default_privacy if yt_account else config.get("default_privacy", "private")),
                made_for_kids=bool(yt_account.made_for_kids if yt_account else config.get("made_for_kids", False)),
                thumbnail_recommendation=meta["thumbnail_recommendation"],
                disclaimer_text=meta["disclaimer_text"],
                disclaimer_attached=bool(meta["disclaimer_attached"]),
            )
            db.add(target)
        elif plat == "instagram":
            meta = generated["instagram"]
            target = PublishPlatformTarget(
                publish_job_id=job.id,
                social_account_id=ig_account.id if ig_account else None,
                platform="instagram",
                status=initial_status,
                progress_percent=0.0,
                caption=meta["caption"],
                hashtags_json=json.dumps(meta["hashtags"]),
                tags_json="[]",
                thumbnail_recommendation=meta["thumbnail_recommendation"],
                disclaimer_text=meta["disclaimer_text"],
                disclaimer_attached=bool(meta["disclaimer_attached"]),
            )
            db.add(target)

    await db.commit()
    loaded = (
        await db.execute(
            select(PublishJob)
            .options(selectinload(PublishJob.targets))
            .where(PublishJob.id == job.id)
        )
    ).scalar_one()
    return loaded


async def regenerate_publish_job_metadata(
    db: AsyncSession,
    job_id: str,
    platform: Optional[str] = None,
) -> PublishJob:
    job = (
        await db.execute(
            select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job_id)
        )
    ).scalar_one_or_none()
    if not job:
        raise NotFoundError(f"PublishJob '{job_id}' not found.")

    clip, track, highlight, transcript_excerpt = await _load_clip_context(db, job.clip_id)
    config = await get_publishing_config(db)
    yt_account = await get_selected_account(db, "youtube")
    template = (yt_account.description_template if yt_account and yt_account.description_template else config.get("channel_description_template", ""))
    disclaimer = (yt_account.mandatory_disclaimer if yt_account and yt_account.mandatory_disclaimer else config.get("mandatory_disclaimer", DEFAULT_YOUTUBE_DISCLAIMER))
    disc_req = bool(yt_account.disclaimer_required if yt_account else config.get("disclaimer_required", True))

    generated = generate_social_metadata_for_clip(
        clip=clip,
        subtitle_track=track,
        highlight=highlight,
        transcript_excerpt=transcript_excerpt,
        description_template=template,
        mandatory_disclaimer=disclaimer,
        disclaimer_required=disc_req,
        default_category_id=yt_account.default_category_id if yt_account else "22",
    )

    target_plat = platform.strip().lower() if platform else None
    for t in job.targets:
        if target_plat and t.platform != target_plat:
            continue
        if t.status == "PUBLISHED":
            continue
        if t.platform == "youtube":
            m = generated["youtube"]
            t.title = m["title"][:100]
            t.description = m["description"]
            t.hashtags_json = json.dumps(m["hashtags"])
            t.tags_json = json.dumps(m["tags"])
            t.category_id = m["category_id"]
            t.thumbnail_recommendation = m["thumbnail_recommendation"]
            t.disclaimer_text = m["disclaimer_text"]
            t.disclaimer_attached = bool(m["disclaimer_attached"])
        elif t.platform == "instagram":
            m = generated["instagram"]
            t.caption = m["caption"]
            t.hashtags_json = json.dumps(m["hashtags"])
            t.thumbnail_recommendation = m["thumbnail_recommendation"]
            t.disclaimer_text = m["disclaimer_text"]
            t.disclaimer_attached = bool(m["disclaimer_attached"])

    await db.commit()
    await db.refresh(job)
    return job


async def update_publish_target(
    db: AsyncSession,
    job_id: str,
    target_id: str,
    payload: Dict[str, Any],
) -> PublishJob:
    job = (
        await db.execute(
            select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job_id)
        )
    ).scalar_one_or_none()
    if not job:
        raise NotFoundError(f"PublishJob '{job_id}' not found.")

    target = next((t for t in job.targets if t.id == target_id), None)
    if not target:
        raise NotFoundError(f"PublishPlatformTarget '{target_id}' not found on job '{job_id}'.")
    if target.status == "PUBLISHED":
        raise ConflictError("Cannot edit metadata on an already published platform target.")

    config = await get_publishing_config(db)
    acc = await db.get(SocialAccount, target.social_account_id) if target.social_account_id else None
    disc_required = bool(acc.disclaimer_required if acc else config.get("disclaimer_required", True))
    mandatory_disc = (target.disclaimer_text or (acc.mandatory_disclaimer if acc else "") or config.get("mandatory_disclaimer") or DEFAULT_YOUTUBE_DISCLAIMER).strip()

    if "title" in payload and payload["title"] is not None:
        cleaned_title = str(payload["title"]).strip()
        if target.platform == "youtube" and not cleaned_title:
            raise ValidationError("YouTube title cannot be empty.")
        target.title = cleaned_title[:100]

    if "caption" in payload and payload["caption"] is not None:
        target.caption = str(payload["caption"]).strip()

    if "description" in payload and payload["description"] is not None:
        new_desc = str(payload["description"]).strip()
        if target.platform == "youtube" and disc_required:
            if mandatory_disc not in new_desc:
                raise ValidationError(
                    "Mandatory YouTube disclaimer cannot be removed while disclaimer_required is enabled."
                )
            full_desc, resolved_disc, attached = enforce_mandatory_disclaimer(
                description=new_desc,
                template="",
                mandatory_disclaimer=mandatory_disc,
                required=True,
            )
            target.description = full_desc
            target.disclaimer_text = resolved_disc
            target.disclaimer_attached = attached
        else:
            target.description = new_desc

    if "hashtags" in payload and payload["hashtags"] is not None:
        tags = [f"#{str(h).strip().lstrip('#')}" for h in payload["hashtags"] if str(h).strip()]
        target.hashtags_json = json.dumps(tags)

    if "tags" in payload and payload["tags"] is not None:
        tags = [str(t).strip() for t in payload["tags"] if str(t).strip()]
        target.tags_json = json.dumps(tags)

    if "category_id" in payload and payload["category_id"] is not None:
        target.category_id = str(payload["category_id"]).strip() or "22"

    if "privacy_status" in payload and payload["privacy_status"] is not None:
        priv = str(payload["privacy_status"]).strip().lower()
        if priv not in {"private", "unlisted", "public"}:
            raise ValidationError("privacy_status must be private, unlisted, or public.")
        target.privacy_status = priv

    if "made_for_kids" in payload and payload["made_for_kids"] is not None:
        target.made_for_kids = bool(payload["made_for_kids"])

    await db.commit()
    await db.refresh(job)
    return job


async def _resolve_mp4_for_publish_job(db: AsyncSession, job: PublishJob) -> Path:
    exp = await db.get(ExportJob, job.export_job_id) if job.export_job_id else None
    if not exp or exp.status != "COMPLETED":
        exp = (
            await db.execute(
                select(ExportJob)
                .where(ExportJob.clip_id == job.clip_id, ExportJob.status == "COMPLETED")
                .order_by(ExportJob.completed_at.desc(), ExportJob.created_at.desc())
            )
        ).scalars().first()
        if exp:
            job.export_job_id = exp.id
            await db.commit()

    if not exp:
        exp = await render_burn_in_inline_for_clip(db, job.clip_id, force_cpu=False)
        job.export_job_id = exp.id
        await db.commit()

    disk_path = resolve_export_disk_path(exp.output_path)
    if not disk_path or not disk_path.exists() or disk_path.stat().st_size <= 0:
        raise ValidationError("Rendered MP4 export file does not exist on disk yet. Render export before publishing.")
    return disk_path


async def execute_publish_job(
    job_id: str,
    *,
    target_platforms: Optional[Iterable[str]] = None,
    allow_duplicate: bool = False,
    http_client: Optional[httpx.AsyncClient] = None,
    session_factory=None,
) -> Optional[PublishJob]:
    """Executes all eligible targets for a PublishJob with strict per-platform failure isolation."""
    factory = session_factory or AsyncSessionLocal
    wanted = {p.strip().lower() for p in target_platforms} if target_platforms else None

    ACTIVE_PUBLISH_JOB_IDS.add(job_id)
    try:
        async with factory() as db:
            job = (
                await db.execute(
                    select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job_id)
                )
            ).scalar_one_or_none()
            if not job:
                return None

            if job_id in CANCELLED_PUBLISH_JOB_IDS or job.overall_status == "CANCELLED":
                return job

            # Rights gate verification strictly prior to external upload
            rights = (
                await db.execute(select(ClipRightsReview).where(ClipRightsReview.clip_id == job.clip_id))
            ).scalar_one_or_none()
            if not rights or rights.review_status != RIGHTS_CONFIRMED or not rights.user_confirmed_rights:
                job.rights_status_snapshot = rights.review_status if rights else RIGHTS_UNKNOWN
                for t in job.targets:
                    if t.status != "PUBLISHED":
                        t.status = "REVIEW_REQUIRED"
                        t.error_message = "Publishing blocked until Content Rights Checklist is confirmed."
                job.overall_status = compute_overall_publish_status(job.targets)
                await db.commit()
                return job

            job.rights_status_snapshot = RIGHTS_CONFIRMED
            job.started_at = job.started_at or _utcnow()
            job.overall_status = "UPLOADING"
            await db.commit()

            try:
                mp4_path = await _resolve_mp4_for_publish_job(db, job)
            except Exception as exc:
                safe_err = redact_secrets(str(exc)) or "Failed preparing burned MP4 for upload."
                for t in job.targets:
                    if wanted and t.platform not in wanted:
                        continue
                    if t.status != "PUBLISHED":
                        t.status = "FAILED"
                        t.error_message = safe_err
                job.overall_status = compute_overall_publish_status(job.targets)
                job.completed_at = _utcnow()
                await db.commit()
                return job

            for target in job.targets:
                if wanted and target.platform not in wanted:
                    continue
                if target.status == "PUBLISHED":
                    continue
                if job_id in CANCELLED_PUBLISH_JOB_IDS:
                    target.status = "CANCELLED"
                    target.error_message = "Cancelled by user."
                    await db.commit()
                    continue

                account = (
                    await db.get(SocialAccount, target.social_account_id)
                    if target.social_account_id
                    else await get_selected_account(db, target.platform)
                )
                if not account or account.status == "DISCONNECTED":
                    target.status = "FAILED"
                    target.error_message = f"No active connected {target.platform.capitalize()} account found."
                    await db.commit()
                    continue

                target.social_account_id = account.id
                await db.commit()

                try:
                    if target.platform == "youtube":
                        await publish_target_to_youtube(
                            db,
                            job,
                            target,
                            account,
                            mp4_path,
                            allow_duplicate=allow_duplicate,
                            cancel_check=lambda: job_id in CANCELLED_PUBLISH_JOB_IDS,
                            http_client=http_client,
                        )
                    elif target.platform == "instagram":
                        await publish_target_to_instagram(
                            db,
                            job,
                            target,
                            account,
                            mp4_path,
                            allow_duplicate=allow_duplicate,
                            cancel_check=lambda: job_id in CANCELLED_PUBLISH_JOB_IDS,
                            http_client=http_client,
                        )
                except InterruptedError:
                    target.status = "CANCELLED"
                    target.error_message = "Cancelled by user."
                    await db.commit()
                except Exception as exc:
                    safe_err = redact_secrets(str(exc)) or f"{target.platform.capitalize()} publish failed."
                    target.status = "FAILED"
                    target.error_message = safe_err
                    await db.commit()
                    logger.warning("Isolated failure on job=%s platform=%s: %s", job.id, target.platform, safe_err)

            await db.refresh(job)
            job.overall_status = compute_overall_publish_status(job.targets, current_job_status=job.overall_status)
            if job.overall_status in {"PUBLISHED", "FAILED", "CANCELLED"}:
                job.completed_at = _utcnow()
            await db.commit()
            loaded = (
                await db.execute(
                    select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job.id)
                )
            ).scalar_one()
            return loaded
    finally:
        ACTIVE_PUBLISH_JOB_IDS.discard(job_id)
        CANCELLED_PUBLISH_JOB_IDS.discard(job_id)


async def trigger_or_schedule_publish_job(
    db: AsyncSession,
    job_id: str,
    *,
    mode: str = "IMMEDIATE",
    scheduled_for: Optional[datetime] = None,
    platforms: Optional[List[str]] = None,
    retry_failed_only: bool = False,
) -> Tuple[PublishJob, bool]:
    """Transitions eligible targets to READY/SCHEDULED after checking rights and schedules background run."""
    job = (
        await db.execute(
            select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job_id)
        )
    ).scalar_one_or_none()
    if not job:
        raise NotFoundError(f"PublishJob '{job_id}' not found.")

    rights = (
        await db.execute(select(ClipRightsReview).where(ClipRightsReview.clip_id == job.clip_id))
    ).scalar_one_or_none()
    if not rights or rights.review_status != RIGHTS_CONFIRMED or not rights.user_confirmed_rights:
        for t in job.targets:
            if t.status != "PUBLISHED":
                t.status = "REVIEW_REQUIRED"
                t.error_message = "Complete and confirm the Content Rights Checklist before publishing."
        job.rights_status_snapshot = rights.review_status if rights else RIGHTS_UNKNOWN
        job.overall_status = compute_overall_publish_status(job.targets)
        await db.commit()
        raise ConflictError("Publishing blocked until Content Rights Checklist is confirmed (RIGHTS_CONFIRMED).")

    norm_mode = mode.strip().upper()
    if norm_mode not in {"IMMEDIATE", "SCHEDULED"}:
        raise ValidationError("mode must be IMMEDIATE or SCHEDULED.")

    sched_dt = _as_aware_utc(scheduled_for)
    if norm_mode == "SCHEDULED" and (sched_dt is None or sched_dt <= _utcnow()):
        raise ValidationError("scheduled_for must be a future UTC timestamp.")

    wanted = {p.strip().lower() for p in platforms} if platforms else None
    changed = 0
    for t in job.targets:
        if wanted and t.platform not in wanted:
            continue
        if t.status == "PUBLISHED":
            continue
        if retry_failed_only and t.status not in {"FAILED", "CANCELLED", "REVIEW_REQUIRED", "DRAFT"}:
            continue
        t.status = "SCHEDULED" if norm_mode == "SCHEDULED" else "READY"
        t.error_message = None
        changed += 1

    if changed == 0:
        raise ConflictError("No unpublished or retryable platform targets matched this request.")

    job.rights_status_snapshot = RIGHTS_CONFIRMED
    job.schedule_mode = norm_mode
    job.scheduled_for = sched_dt if norm_mode == "SCHEDULED" else None
    job.overall_status = "SCHEDULED" if norm_mode == "SCHEDULED" else "READY"
    job.completed_at = None
    await db.commit()
    await db.refresh(job)
    return job, norm_mode == "IMMEDIATE"


async def cancel_publish_job(db: AsyncSession, job_id: str) -> PublishJob:
    job = (
        await db.execute(
            select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job_id)
        )
    ).scalar_one_or_none()
    if not job:
        raise NotFoundError(f"PublishJob '{job_id}' not found.")

    CANCELLED_PUBLISH_JOB_IDS.add(job_id)
    for t in job.targets:
        if t.status != "PUBLISHED":
            t.status = "CANCELLED"
            t.error_message = "Cancelled by user."
    job.overall_status = compute_overall_publish_status(job.targets, current_job_status="CANCELLED")
    job.completed_at = _utcnow()
    await db.commit()
    await db.refresh(job)
    return job


async def build_manual_publish_package(db: AsyncSession, job_id: str) -> Dict[str, Any]:
    """Returns copy-ready captions, titles, tags, disclaimers, and download URL for manual posting."""
    job = (
        await db.execute(
            select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job_id)
        )
    ).scalar_one_or_none()
    if not job:
        raise NotFoundError(f"PublishJob '{job_id}' not found.")

    clip = await db.get(Clip, job.clip_id)
    exp = await db.get(ExportJob, job.export_job_id) if job.export_job_id else None
    if not exp or exp.status != "COMPLETED":
        exp = (
            await db.execute(
                select(ExportJob)
                .where(ExportJob.clip_id == job.clip_id, ExportJob.status == "COMPLETED")
                .order_by(ExportJob.completed_at.desc())
            )
        ).scalars().first()

    download_url = f"/api/v1/exports/{exp.id}/download" if exp else None
    platforms_payload: Dict[str, Any] = {}
    for t in job.targets:
        platforms_payload[t.platform] = {
            "title": t.title,
            "caption": t.caption,
            "description": t.description,
            "hashtags": _parse_json_list(t.hashtags_json),
            "tags": _parse_json_list(t.tags_json),
            "category_id": t.category_id,
            "privacy_status": t.privacy_status,
            "thumbnail_recommendation": t.thumbnail_recommendation,
            "disclaimer_text": t.disclaimer_text,
        }

    return {
        "publish_job_id": job.id,
        "clip_id": job.clip_id,
        "clip_title": clip.title if clip else None,
        "export_job_id": exp.id if exp else None,
        "download_url": download_url,
        "platforms": platforms_payload,
    }


async def reconcile_interrupted_publish_jobs(db: AsyncSession) -> Dict[str, int]:
    """Safely reconciles orphaned UPLOADING publish jobs on startup without disturbing PUBLISHED targets."""
    recovered_targets = 0
    reconciled_jobs = 0
    jobs = (
        await db.execute(
            select(PublishJob)
            .options(selectinload(PublishJob.targets))
            .where(PublishJob.overall_status.in_(["UPLOADING", "READY"]))
        )
    ).scalars().all()

    for job in jobs:
        job_touched = False
        for t in job.targets:
            if t.status == "UPLOADING":
                t.status = "FAILED"
                t.error_message = "Upload interrupted by server restart or crash; retry cleanly."
                t.temp_media_token = None
                t.temp_media_expires_at = None
                recovered_targets += 1
                job_touched = True
        if job_touched or job.overall_status == "UPLOADING":
            job.overall_status = compute_overall_publish_status(job.targets, current_job_status=job.overall_status)
            reconciled_jobs += 1

    # Revoke any leftover temporary IG tokens unconditionally on startup
    stale_tokens = (
        await db.execute(
            select(PublishPlatformTarget).where(PublishPlatformTarget.temp_media_token.is_not(None))
        )
    ).scalars().all()
    for st in stale_tokens:
        st.temp_media_token = None
        st.temp_media_expires_at = None

    if reconciled_jobs > 0 or stale_tokens:
        await db.commit()
    return {"reconciled_publish_jobs": reconciled_jobs, "recovered_publish_targets": recovered_targets}
