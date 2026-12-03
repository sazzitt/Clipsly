"""Official Instagram Content Publishing API publisher for Reels.

Requirements enforced honestly:
- Requires an Instagram Professional (Business or Creator) account; personal
  consumer accounts are rejected cleanly.
- Never uses browser automation or password credentials.
- Instagram's Graph API fetches the MP4 via a publicly reachable HTTPS URL;
  therefore requires BOTH explicit user consent (`temp_media_host_consent=True`)
  AND an HTTPS base URL (`temp_media_base_url`) configured by the user.
- Temporary serving tokens auto-expire and are immediately revoked on completion/failure.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import secrets
from typing import Callable, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.exceptions import ConflictError, ValidationError
from backend.app.models.publishing import PublishJob, PublishPlatformTarget, SocialAccount
from backend.app.services.publishing.oauth_service import (
    ELIGIBLE_IG_ACCOUNT_TYPES,
    META_GRAPH_BASE,
    ensure_valid_access_token,
)
from backend.app.services.publishing.token_crypto import redact_secrets

logger = logging.getLogger("clipsly.publishing.instagram")


async def check_duplicate_instagram_publish(
    db: AsyncSession,
    clip_id: str,
    social_account_id: str,
    exclude_target_id: Optional[str] = None,
) -> Optional[PublishPlatformTarget]:
    stmt = (
        select(PublishPlatformTarget)
        .join(PublishJob, PublishPlatformTarget.publish_job_id == PublishJob.id)
        .where(
            PublishJob.clip_id == clip_id,
            PublishPlatformTarget.platform == "instagram",
            PublishPlatformTarget.social_account_id == social_account_id,
            PublishPlatformTarget.status == "PUBLISHED",
        )
    )
    if exclude_target_id:
        stmt = stmt.where(PublishPlatformTarget.id != exclude_target_id)
    return (await db.execute(stmt)).scalar_one_or_none()


def validate_instagram_publishing_prerequisites(account: SocialAccount) -> None:
    if account.account_type.upper() not in ELIGIBLE_IG_ACCOUNT_TYPES or account.status == "INELIGIBLE":
        raise ValidationError(
            "Instagram automated publishing is only supported for Instagram Professional "
            "(Business or Creator) accounts via the official Graph API. Personal accounts must publish manually."
        )
    if not account.temp_media_host_consent:
        raise ValidationError(
            "Temporary public HTTPS video hosting consent is disabled for Instagram. "
            "Enable explicit temporary HTTPS consent in Settings or download the clip and upload manually."
        )
    base_url = (account.temp_media_base_url or "").strip()
    if not base_url.startswith("https://"):
        raise ValidationError(
            "Instagram Content Publishing API requires a publicly reachable HTTPS base URL "
            "(e.g. an HTTPS reverse-proxy/tunnel URL pointing to Clipsly). Configure temp_media_base_url or publish manually."
        )


async def publish_target_to_instagram(
    db: AsyncSession,
    job: PublishJob,
    target: PublishPlatformTarget,
    account: SocialAccount,
    mp4_path: Path,
    *,
    allow_duplicate: bool = False,
    poll_interval_seconds: float = 2.0,
    max_poll_attempts: int = 30,
    cancel_check: Optional[Callable[[], bool]] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> PublishPlatformTarget:
    """Publishes an exported MP4 Reel via Instagram Graph API containers and revokes temp URLs cleanly."""
    if not mp4_path.exists() or not mp4_path.is_file() or mp4_path.stat().st_size <= 0:
        raise ValidationError("Exported MP4 file for Instagram upload is missing or empty.")

    if target.status == "PUBLISHED":
        return target

    validate_instagram_publishing_prerequisites(account)

    if not allow_duplicate:
        prior = await check_duplicate_instagram_publish(
            db, job.clip_id, account.id, exclude_target_id=target.id
        )
        if prior is not None:
            raise ConflictError(
                f"Duplicate upload blocked: clip was already published to Instagram '{account.account_name}' "
                f"({prior.external_url or prior.external_media_id})."
            )

    base_url = (account.temp_media_base_url or "").strip().rstrip("/")
    temp_token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)
    public_media_url = f"{base_url}/api/v1/publishing/temp-media/{temp_token}"

    target.status = "UPLOADING"
    target.progress_percent = 10.0
    target.error_message = None
    target.attempt_count += 1
    target.temp_media_token = temp_token
    target.temp_media_expires_at = expires_at
    target.temp_hosted_url = public_media_url
    await db.commit()

    close_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=30.0)
    access_token = ""

    try:
        access_token = await ensure_valid_access_token(db, account, http_client=client)
        ig_user_id = account.external_account_id

        # 1. Create Reels media container
        create_resp = await client.post(
            f"{META_GRAPH_BASE}/{ig_user_id}/media",
            params={"access_token": access_token},
            json={
                "media_type": "REELS",
                "video_url": public_media_url,
                "caption": (target.caption or "")[:2200],
                "share_to_feed": True,
            },
        )
        if create_resp.status_code >= 400:
            err = redact_secrets(create_resp.text, [access_token, temp_token])
            raise ValidationError(f"Instagram container creation failed ({create_resp.status_code}): {err}")

        container_id = str((create_resp.json() or {}).get("id") or "")
        if not container_id:
            raise ValidationError("Instagram container creation did not return a container id.")

        target.container_id = container_id
        target.progress_percent = 40.0
        await db.commit()

        # 2. Poll container processing status
        ready = False
        for attempt in range(max(1, max_poll_attempts)):
            if cancel_check and cancel_check():
                raise InterruptedError("Instagram publishing cancelled by user.")
            status_resp = await client.get(
                f"{META_GRAPH_BASE}/{container_id}",
                params={"fields": "status_code,status", "access_token": access_token},
            )
            if status_resp.status_code >= 400:
                err = redact_secrets(status_resp.text, [access_token])
                raise ValidationError(f"Instagram status polling failed ({status_resp.status_code}): {err}")
            st_data = status_resp.json() or {}
            st_code = str(st_data.get("status_code") or "").upper()
            if st_code == "FINISHED":
                ready = True
                break
            if st_code in {"ERROR", "EXPIRED"}:
                raise ValidationError(
                    f"Instagram media processing failed ({st_code}): {redact_secrets(str(st_data), [access_token])}"
                )
            target.progress_percent = round(min(78.0, 40.0 + ((attempt + 1) * 1.5)), 1)
            await db.commit()
            if poll_interval_seconds > 0:
                await asyncio.sleep(poll_interval_seconds)

        if not ready:
            raise ValidationError("Instagram container processing timed out before reaching FINISHED status.")

        # 3. Publish finished container
        target.progress_percent = 85.0
        await db.commit()
        pub_resp = await client.post(
            f"{META_GRAPH_BASE}/{ig_user_id}/media_publish",
            params={"creation_id": container_id, "access_token": access_token},
        )
        if pub_resp.status_code >= 400:
            err = redact_secrets(pub_resp.text, [access_token])
            raise ValidationError(f"Instagram media_publish failed ({pub_resp.status_code}): {err}")

        media_id = str((pub_resp.json() or {}).get("id") or "")
        if not media_id:
            raise ValidationError("Instagram media_publish succeeded without returning a media id.")

        permalink = f"https://www.instagram.com/reel/{media_id}/"
        link_resp = await client.get(
            f"{META_GRAPH_BASE}/{media_id}",
            params={"fields": "permalink", "access_token": access_token},
        )
        if link_resp.status_code == 200 and link_resp.json().get("permalink"):
            permalink = str(link_resp.json()["permalink"])

        target.external_media_id = media_id
        target.external_url = permalink
        target.status = "PUBLISHED"
        target.progress_percent = 100.0
        target.error_message = None
        target.published_at = datetime.now(timezone.utc)
        await db.commit()
        logger.info("Published Instagram Reel external_id=%s clip_id=%s", media_id, job.clip_id)
        return target
    finally:
        # Auto-cleanup & immediate revocation of temporary public exposure token
        target.temp_media_token = None
        target.temp_media_expires_at = None
        await db.commit()
        if close_client:
            await client.aclose()
