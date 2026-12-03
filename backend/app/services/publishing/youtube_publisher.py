"""Official YouTube Data API v3 Resumable Upload publisher."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Callable, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.exceptions import ConflictError, ValidationError
from backend.app.models.publishing import (
    DEFAULT_YOUTUBE_DISCLAIMER,
    PublishJob,
    PublishPlatformTarget,
    SocialAccount,
)
from backend.app.services.publishing.config_service import enforce_mandatory_disclaimer
from backend.app.services.publishing.oauth_service import ensure_valid_access_token
from backend.app.services.publishing.token_crypto import redact_secrets

logger = logging.getLogger("clipsly.publishing.youtube")

YOUTUBE_RESUMABLE_INIT_URL = (
    "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
)
CHUNK_SIZE_BYTES = 4 * 1024 * 1024  # 4 MiB multiple of 256 KiB per YouTube resumable upload spec


async def check_duplicate_youtube_publish(
    db: AsyncSession,
    clip_id: str,
    social_account_id: str,
    exclude_target_id: Optional[str] = None,
) -> Optional[PublishPlatformTarget]:
    """Detects whether this clip was already successfully published to the same channel."""
    stmt = (
        select(PublishPlatformTarget)
        .join(PublishJob, PublishPlatformTarget.publish_job_id == PublishJob.id)
        .where(
            PublishJob.clip_id == clip_id,
            PublishPlatformTarget.platform == "youtube",
            PublishPlatformTarget.social_account_id == social_account_id,
            PublishPlatformTarget.status == "PUBLISHED",
        )
    )
    if exclude_target_id:
        stmt = stmt.where(PublishPlatformTarget.id != exclude_target_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def publish_target_to_youtube(
    db: AsyncSession,
    job: PublishJob,
    target: PublishPlatformTarget,
    account: SocialAccount,
    mp4_path: Path,
    *,
    allow_duplicate: bool = False,
    cancel_check: Optional[Callable[[], bool]] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> PublishPlatformTarget:
    """Uploads an exported MP4 to YouTube via the official resumable upload protocol."""
    if not mp4_path.exists() or not mp4_path.is_file() or mp4_path.stat().st_size <= 0:
        raise ValidationError("Exported MP4 file for YouTube upload is missing or empty.")

    if target.status == "PUBLISHED":
        return target

    if not allow_duplicate:
        prior = await check_duplicate_youtube_publish(
            db, job.clip_id, account.id, exclude_target_id=target.id
        )
        if prior is not None:
            raise ConflictError(
                f"Duplicate upload blocked: clip is already published to YouTube channel "
                f"'{account.account_name}' ({prior.external_url or prior.external_media_id})."
            )

    # Mandatory disclaimer verification before upload can ever leave local disk
    full_desc, resolved_disc, attached = enforce_mandatory_disclaimer(
        description=target.description or "",
        template=account.description_template or "",
        mandatory_disclaimer=target.disclaimer_text or account.mandatory_disclaimer or DEFAULT_YOUTUBE_DISCLAIMER,
        required=bool(account.disclaimer_required),
    )
    if account.disclaimer_required and not attached:
        raise ValidationError("Mandatory YouTube disclaimer could not be verified on description.")

    target.description = full_desc
    target.disclaimer_text = resolved_disc
    target.disclaimer_attached = attached
    target.status = "UPLOADING"
    target.progress_percent = 5.0
    target.error_message = None
    target.attempt_count += 1
    await db.commit()

    tags = []
    try:
        tags = json.loads(target.tags_json or "[]")
    except Exception:
        tags = []

    privacy = (target.privacy_status or account.default_privacy or "private").strip().lower()
    if privacy not in {"private", "unlisted", "public"}:
        privacy = "private"

    metadata_body = {
        "snippet": {
            "title": (target.title or "Clipsly Highlight Short")[:100],
            "description": full_desc[:5000],
            "tags": [str(t)[:30] for t in tags[:25]],
            "categoryId": str(target.category_id or account.default_category_id or "22"),
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(target.made_for_kids),
        },
    }

    file_size = mp4_path.stat().st_size
    close_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=120.0)
    access_token = ""

    try:
        access_token = await ensure_valid_access_token(db, account, http_client=client)
        init_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
        }

        init_resp = await client.post(YOUTUBE_RESUMABLE_INIT_URL, headers=init_headers, json=metadata_body)
        if init_resp.status_code == 401:
            access_token = await ensure_valid_access_token(db, account, force_refresh=True, http_client=client)
            init_headers["Authorization"] = f"Bearer {access_token}"
            init_resp = await client.post(YOUTUBE_RESUMABLE_INIT_URL, headers=init_headers, json=metadata_body)

        if init_resp.status_code not in (200, 201):
            err_msg = redact_secrets(init_resp.text, [access_token])
            raise ValidationError(f"YouTube upload session initiation failed ({init_resp.status_code}): {err_msg}")

        upload_url = init_resp.headers.get("Location") or init_resp.headers.get("location")
        if not upload_url:
            raise ValidationError("YouTube resumable upload session did not return a Location URL.")

        target.progress_percent = 15.0
        await db.commit()

        uploaded_payload = None
        offset = 0
        with open(mp4_path, "rb") as fh:
            while offset < file_size:
                if cancel_check and cancel_check():
                    raise InterruptedError("YouTube upload cancelled by user.")
                chunk = fh.read(CHUNK_SIZE_BYTES)
                if not chunk:
                    break
                end_byte = offset + len(chunk) - 1
                put_headers = {
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end_byte}/{file_size}",
                }
                put_resp = await client.put(upload_url, headers=put_headers, content=chunk)
                if put_resp.status_code in (200, 201):
                    uploaded_payload = put_resp.json()
                    offset = end_byte + 1
                    target.progress_percent = 95.0
                    await db.commit()
                    break
                if put_resp.status_code == 308:
                    offset = end_byte + 1
                    pct = 15.0 + (75.0 * (offset / max(1, file_size)))
                    target.progress_percent = round(min(92.0, pct), 1)
                    await db.commit()
                    continue
                err_msg = redact_secrets(put_resp.text, [access_token, upload_url])
                raise ValidationError(f"YouTube chunk upload failed ({put_resp.status_code}): {err_msg}")

        if not uploaded_payload or not uploaded_payload.get("id"):
            raise ValidationError("YouTube upload finished without returning a video ID.")

        video_id = str(uploaded_payload["id"])
        target.external_media_id = video_id
        target.external_url = f"https://youtube.com/shorts/{video_id}"
        target.status = "PUBLISHED"
        target.progress_percent = 100.0
        target.error_message = None
        target.published_at = datetime.now(timezone.utc)
        await db.commit()
        logger.info("Published YouTube Short external_id=%s clip_id=%s", video_id, job.clip_id)
        return target
    finally:
        if close_client:
            await client.aclose()
