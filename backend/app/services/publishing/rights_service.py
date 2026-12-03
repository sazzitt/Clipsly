"""Copyright & Content Rights Checklist service before automated social publishing."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.exceptions import NotFoundError, ValidationError
from backend.app.models.clip import Clip
from backend.app.models.publishing import ClipRightsReview

VALID_OWNERSHIP_VALUES = {
    "OWN_ORIGINAL",
    "LICENSED_PERMISSION",
    "THIRD_PARTY_COMMENTARY",
    "UNKNOWN",
}

RIGHTS_CONFIRMED = "RIGHTS_CONFIRMED"
REVIEW_REQUIRED = "REVIEW_REQUIRED"
RIGHTS_UNKNOWN = "RIGHTS_UNKNOWN"


def evaluate_rights_status(
    source_ownership: str,
    user_confirmed_rights: bool,
    third_party_footage: bool,
    third_party_music: bool,
    attribution_notes: Optional[str] = None,
    license_notes: Optional[str] = None,
) -> tuple[str, str]:
    """Determines persistent rights state and human-readable checklist guidance."""
    ownership = (source_ownership or "UNKNOWN").strip().upper()
    if ownership not in VALID_OWNERSHIP_VALUES:
        raise ValidationError(
            "source_ownership must be one of: OWN_ORIGINAL, LICENSED_PERMISSION, THIRD_PARTY_COMMENTARY, UNKNOWN."
        )

    has_clearance_notes = bool((attribution_notes or "").strip() or (license_notes or "").strip())

    if not user_confirmed_rights or ownership == "UNKNOWN":
        if third_party_footage or third_party_music:
            return (
                REVIEW_REQUIRED,
                "Third-party footage or music is flagged and rights have not been confirmed. Automated publishing is blocked.",
            )
        return (
            RIGHTS_UNKNOWN,
            "Content rights checklist has not been confirmed yet. Confirm ownership or permission before publishing.",
        )

    if (third_party_footage or third_party_music) and ownership != "OWN_ORIGINAL" and not has_clearance_notes:
        return (
            REVIEW_REQUIRED,
            "Third-party audio or footage requires attribution or license clearance notes before auto-publishing.",
        )

    if third_party_music and not has_clearance_notes:
        return (
            REVIEW_REQUIRED,
            "Third-party music flagged: verify license/clearance notes before automated publishing.",
        )

    return (
        RIGHTS_CONFIRMED,
        "Creator confirmed publishing rights on the local checklist. Always adhere to platform copyright rules.",
    )


def serialize_rights_review(clip_id: str, video_id: str, review: Optional[ClipRightsReview]) -> Dict[str, Any]:
    if review is None:
        return {
            "id": None,
            "clip_id": clip_id,
            "video_id": video_id,
            "source_ownership": "UNKNOWN",
            "user_confirmed_rights": False,
            "third_party_footage": False,
            "third_party_music": False,
            "attribution_notes": "",
            "license_notes": "",
            "review_status": RIGHTS_UNKNOWN,
            "reason": "Content rights checklist has not been reviewed yet. Auto-publishing is blocked.",
            "auto_publish_permitted": False,
            "reviewed_at": None,
        }

    status_code, reason = evaluate_rights_status(
        source_ownership=review.source_ownership,
        user_confirmed_rights=review.user_confirmed_rights,
        third_party_footage=review.third_party_footage,
        third_party_music=review.third_party_music,
        attribution_notes=review.attribution_notes,
        license_notes=review.license_notes,
    )
    return {
        "id": review.id,
        "clip_id": review.clip_id,
        "video_id": review.video_id,
        "source_ownership": review.source_ownership,
        "user_confirmed_rights": review.user_confirmed_rights,
        "third_party_footage": review.third_party_footage,
        "third_party_music": review.third_party_music,
        "attribution_notes": review.attribution_notes or "",
        "license_notes": review.license_notes or "",
        "review_status": review.review_status or status_code,
        "reason": reason,
        "auto_publish_permitted": review.review_status == RIGHTS_CONFIRMED and review.user_confirmed_rights,
        "reviewed_at": review.reviewed_at.isoformat() if review.reviewed_at else None,
    }


async def get_clip_rights_review(db: AsyncSession, clip_id: str) -> Dict[str, Any]:
    clip = await db.get(Clip, clip_id)
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")
    review = (
        await db.execute(select(ClipRightsReview).where(ClipRightsReview.clip_id == clip_id))
    ).scalar_one_or_none()
    return serialize_rights_review(clip.id, clip.video_id, review)


async def upsert_clip_rights_review(
    db: AsyncSession,
    clip_id: str,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    clip = await db.get(Clip, clip_id)
    if not clip:
        raise NotFoundError(f"Clip '{clip_id}' not found.")

    ownership = str(payload.get("source_ownership", "UNKNOWN")).strip().upper()
    confirmed = bool(payload.get("user_confirmed_rights", False))
    third_footage = bool(payload.get("third_party_footage", False))
    third_music = bool(payload.get("third_party_music", False))
    attribution = (payload.get("attribution_notes") or "").strip() or None
    license_notes = (payload.get("license_notes") or "").strip() or None

    computed_status, _ = evaluate_rights_status(
        source_ownership=ownership,
        user_confirmed_rights=confirmed,
        third_party_footage=third_footage,
        third_party_music=third_music,
        attribution_notes=attribution,
        license_notes=license_notes,
    )

    review = (
        await db.execute(select(ClipRightsReview).where(ClipRightsReview.clip_id == clip_id))
    ).scalar_one_or_none()

    now = datetime.now(timezone.utc)
    if review is None:
        review = ClipRightsReview(
            clip_id=clip.id,
            video_id=clip.video_id,
            source_ownership=ownership,
            user_confirmed_rights=confirmed,
            third_party_footage=third_footage,
            third_party_music=third_music,
            attribution_notes=attribution,
            license_notes=license_notes,
            review_status=computed_status,
            reviewed_at=now,
        )
        db.add(review)
    else:
        review.source_ownership = ownership
        review.user_confirmed_rights = confirmed
        review.third_party_footage = third_footage
        review.third_party_music = third_music
        review.attribution_notes = attribution
        review.license_notes = license_notes
        review.review_status = computed_status
        review.reviewed_at = now

    await db.commit()
    await db.refresh(review)

    # Synchronize pending PublishJobs & targets for this clip so UI queues reflect rights immediately
    from sqlalchemy.orm import selectinload
    from backend.app.models.publishing import PublishJob

    pending_jobs = (
        await db.execute(
            select(PublishJob)
            .options(selectinload(PublishJob.targets))
            .where(PublishJob.clip_id == clip.id, PublishJob.overall_status.notin_(["PUBLISHED", "CANCELLED"]))
        )
    ).scalars().all()
    if pending_jobs:
        is_ok = review.review_status == RIGHTS_CONFIRMED and review.user_confirmed_rights
        for pjob in pending_jobs:
            pjob.rights_status_snapshot = review.review_status
            for tgt in pjob.targets:
                if tgt.status == "PUBLISHED" or tgt.status == "CANCELLED":
                    continue
                if is_ok:
                    if tgt.status == "REVIEW_REQUIRED":
                        tgt.status = "SCHEDULED" if (pjob.schedule_mode == "SCHEDULED" and pjob.scheduled_for) else "DRAFT"
                        tgt.error_message = None
                else:
                    if tgt.status in {"DRAFT", "READY", "SCHEDULED"}:
                        tgt.status = "REVIEW_REQUIRED"
            statuses = [t.status for t in pjob.targets]
            if statuses:
                if all(s == "PUBLISHED" for s in statuses):
                    pjob.overall_status = "PUBLISHED"
                elif any(s == "UPLOADING" for s in statuses):
                    pjob.overall_status = "UPLOADING"
                elif any(s == "SCHEDULED" for s in statuses):
                    pjob.overall_status = "SCHEDULED"
                elif any(s == "REVIEW_REQUIRED" for s in statuses):
                    pjob.overall_status = "REVIEW_REQUIRED"
                elif any(s == "READY" for s in statuses):
                    pjob.overall_status = "READY"
                elif any(s == "FAILED" for s in statuses):
                    pjob.overall_status = "FAILED"
                else:
                    pjob.overall_status = "DRAFT"
        await db.commit()

    return serialize_rights_review(clip.id, clip.video_id, review)
