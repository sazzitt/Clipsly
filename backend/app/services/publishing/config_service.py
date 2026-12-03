"""Persistent publishing configuration, OAuth client credentials, and mandatory disclaimers."""

from __future__ import annotations

from typing import Any, Dict, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import settings
from backend.app.core.exceptions import ValidationError
from backend.app.models.publishing import DEFAULT_YOUTUBE_DISCLAIMER
from backend.app.models.setting import ApplicationSetting
from backend.app.services.publishing.token_crypto import decrypt_secret, encrypt_secret

PUBLISHING_SETTING_DEFAULTS: Dict[str, tuple[str, str, str]] = {
    "publishing.auto_publish_enabled": ("false", "PUBLISHING", "Automatically prepare/publish eligible AI clips"),
    "publishing.youtube_enabled": ("true", "PUBLISHING", "Enable YouTube as a publishing target when connected"),
    "publishing.instagram_enabled": ("true", "PUBLISHING", "Enable Instagram as a publishing target when connected"),
    "publishing.default_privacy": ("private", "PUBLISHING", "Default YouTube privacy status (private|unlisted|public)"),
    "publishing.made_for_kids": ("false", "PUBLISHING", "Default YouTube made-for-kids audience flag"),
    "publishing.channel_description_template": ("", "PUBLISHING", "Optional reusable channel footer before disclaimer"),
    "publishing.mandatory_disclaimer": (
        DEFAULT_YOUTUBE_DISCLAIMER,
        "PUBLISHING",
        "Mandatory YouTube copyright/transformative notice appended to every upload",
    ),
    "publishing.disclaimer_required": ("true", "PUBLISHING", "Prevent removal of mandatory disclaimer on YouTube uploads"),
    "publishing.youtube_client_id": ("", "PUBLISHING", "YouTube OAuth 2.0 Client ID"),
    "publishing.youtube_client_secret_enc": ("", "PUBLISHING", "Encrypted YouTube OAuth 2.0 Client Secret"),
    "publishing.instagram_client_id": ("", "PUBLISHING", "Meta/Instagram OAuth Client ID"),
    "publishing.instagram_client_secret_enc": ("", "PUBLISHING", "Encrypted Meta/Instagram OAuth Client Secret"),
}

VALID_PRIVACY_STATUSES = {"private", "unlisted", "public"}


def _parse_bool(raw: Any, default: bool = False) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


async def _get_raw_publishing_settings(db: AsyncSession) -> Dict[str, str]:
    stmt = select(ApplicationSetting).where(ApplicationSetting.key.like("publishing.%"))
    rows = (await db.execute(stmt)).scalars().all()
    values = {k: default[0] for k, default in PUBLISHING_SETTING_DEFAULTS.items()}
    for row in rows:
        values[row.key] = row.value
    return values


async def _upsert_setting(db: AsyncSession, key: str, value: str, category: str = "PUBLISHING", description: str = "") -> None:
    row = (await db.execute(select(ApplicationSetting).where(ApplicationSetting.key == key))).scalar_one_or_none()
    if row:
        row.value = value
        if description:
            row.description = description
    else:
        db.add(ApplicationSetting(key=key, value=value, category=category, description=description))


async def get_publishing_config(db: AsyncSession) -> Dict[str, Any]:
    """Returns sanitized publishing preferences and OAuth client credential availability."""
    raw = await _get_raw_publishing_settings(db)
    yt_cid = (settings.YOUTUBE_CLIENT_ID or raw.get("publishing.youtube_client_id") or "").strip()
    yt_sec_set = bool(settings.YOUTUBE_CLIENT_SECRET or raw.get("publishing.youtube_client_secret_enc"))
    ig_cid = (settings.INSTAGRAM_CLIENT_ID or raw.get("publishing.instagram_client_id") or "").strip()
    ig_sec_set = bool(settings.INSTAGRAM_CLIENT_SECRET or raw.get("publishing.instagram_client_secret_enc"))

    disclaimer = (raw.get("publishing.mandatory_disclaimer") or "").strip() or DEFAULT_YOUTUBE_DISCLAIMER
    privacy = (raw.get("publishing.default_privacy") or "private").strip().lower()
    if privacy not in VALID_PRIVACY_STATUSES:
        privacy = "private"

    return {
        "auto_publish_enabled": _parse_bool(raw.get("publishing.auto_publish_enabled"), False),
        "youtube_enabled": _parse_bool(raw.get("publishing.youtube_enabled"), True),
        "instagram_enabled": _parse_bool(raw.get("publishing.instagram_enabled"), True),
        "default_privacy": privacy,
        "made_for_kids": _parse_bool(raw.get("publishing.made_for_kids"), False),
        "channel_description_template": raw.get("publishing.channel_description_template") or "",
        "mandatory_disclaimer": disclaimer,
        "disclaimer_required": _parse_bool(raw.get("publishing.disclaimer_required"), True),
        "youtube_client_id": yt_cid,
        "has_youtube_credentials": bool(yt_cid and yt_sec_set),
        "instagram_client_id": ig_cid,
        "has_instagram_credentials": bool(ig_cid and ig_sec_set),
        "local_scheduler_notice": (
            "Scheduled uploads execute inside the local Clipsly backend and require your workstation "
            "and Clipsly server to remain running at the scheduled time."
        ),
        "disclaimer_legal_notice": (
            "Important: Attaching a disclaimer is informational transparency only. It does NOT override "
            "platform copyright rules, grant rights to third-party footage/music, guarantee Fair Use, "
            "or prevent YouTube/Instagram copyright claims or takedowns."
        ),
        "instagram_api_notice": (
            "Instagram automated API publishing requires an Instagram Professional (Business or Creator) "
            "account linked to the Instagram Graph / Login Publishing API and an explicit temporary HTTPS "
            "video URL. Personal consumer accounts and browser password automation are not supported."
        ),
    }


async def update_publishing_config(db: AsyncSession, updates: Dict[str, Any]) -> Dict[str, Any]:
    """Validates and updates publishing preferences and encrypted OAuth app secrets."""
    if "default_privacy" in updates and updates["default_privacy"] is not None:
        privacy = str(updates["default_privacy"]).strip().lower()
        if privacy not in VALID_PRIVACY_STATUSES:
            raise ValidationError("default_privacy must be one of: private, unlisted, public.")
        await _upsert_setting(db, "publishing.default_privacy", privacy)

    if "auto_publish_enabled" in updates and updates["auto_publish_enabled"] is not None:
        await _upsert_setting(db, "publishing.auto_publish_enabled", "true" if _parse_bool(updates["auto_publish_enabled"]) else "false")

    if "youtube_enabled" in updates and updates["youtube_enabled"] is not None:
        await _upsert_setting(db, "publishing.youtube_enabled", "true" if _parse_bool(updates["youtube_enabled"]) else "false")

    if "instagram_enabled" in updates and updates["instagram_enabled"] is not None:
        await _upsert_setting(db, "publishing.instagram_enabled", "true" if _parse_bool(updates["instagram_enabled"]) else "false")

    if "made_for_kids" in updates and updates["made_for_kids"] is not None:
        await _upsert_setting(db, "publishing.made_for_kids", "true" if _parse_bool(updates["made_for_kids"]) else "false")

    if "channel_description_template" in updates and updates["channel_description_template"] is not None:
        await _upsert_setting(db, "publishing.channel_description_template", str(updates["channel_description_template"]).strip())

    if "mandatory_disclaimer" in updates and updates["mandatory_disclaimer"] is not None:
        cleaned_disc = str(updates["mandatory_disclaimer"]).strip()
        if not cleaned_disc:
            raise ValidationError("Mandatory YouTube disclaimer cannot be empty.")
        await _upsert_setting(db, "publishing.mandatory_disclaimer", cleaned_disc)

    if "disclaimer_required" in updates and updates["disclaimer_required"] is not None:
        await _upsert_setting(db, "publishing.disclaimer_required", "true" if _parse_bool(updates["disclaimer_required"], True) else "false")

    if "youtube_client_id" in updates and updates["youtube_client_id"] is not None:
        await _upsert_setting(db, "publishing.youtube_client_id", str(updates["youtube_client_id"]).strip())

    if "youtube_client_secret" in updates and updates["youtube_client_secret"] is not None:
        secret_val = str(updates["youtube_client_secret"]).strip()
        enc = encrypt_secret(secret_val) if secret_val else ""
        await _upsert_setting(db, "publishing.youtube_client_secret_enc", enc or "")

    if "instagram_client_id" in updates and updates["instagram_client_id"] is not None:
        await _upsert_setting(db, "publishing.instagram_client_id", str(updates["instagram_client_id"]).strip())

    if "instagram_client_secret" in updates and updates["instagram_client_secret"] is not None:
        secret_val = str(updates["instagram_client_secret"]).strip()
        enc = encrypt_secret(secret_val) if secret_val else ""
        await _upsert_setting(db, "publishing.instagram_client_secret_enc", enc or "")

    await db.commit()
    return await get_publishing_config(db)


async def get_oauth_client_credentials(db: AsyncSession, platform: str) -> tuple[str, str, str]:
    """Resolves OAuth (client_id, client_secret, redirect_uri) from env or encrypted DB settings."""
    plat = platform.strip().lower()
    raw = await _get_raw_publishing_settings(db)
    if plat == "youtube":
        cid = (settings.YOUTUBE_CLIENT_ID or raw.get("publishing.youtube_client_id") or "").strip()
        csec = settings.YOUTUBE_CLIENT_SECRET
        if not csec and raw.get("publishing.youtube_client_secret_enc"):
            csec = decrypt_secret(raw["publishing.youtube_client_secret_enc"])
        return cid, (csec or "").strip(), settings.YOUTUBE_REDIRECT_URI
    if plat == "instagram":
        cid = (settings.INSTAGRAM_CLIENT_ID or raw.get("publishing.instagram_client_id") or "").strip()
        csec = settings.INSTAGRAM_CLIENT_SECRET
        if not csec and raw.get("publishing.instagram_client_secret_enc"):
            csec = decrypt_secret(raw["publishing.instagram_client_secret_enc"])
        return cid, (csec or "").strip(), settings.INSTAGRAM_REDIRECT_URI
    raise ValidationError(f"Unsupported OAuth platform '{platform}'.")


def enforce_mandatory_disclaimer(
    description: str,
    template: str = "",
    mandatory_disclaimer: str = DEFAULT_YOUTUBE_DISCLAIMER,
    required: bool = True,
) -> tuple[str, str, bool]:
    """Ensures channel template and mandatory disclaimer stay attached without duplication."""
    normalized_disc = (mandatory_disclaimer or "").strip()
    if required and not normalized_disc:
        normalized_disc = DEFAULT_YOUTUBE_DISCLAIMER

    body = (description or "").strip()
    tmpl = (template or "").strip()
    if tmpl and tmpl not in body:
        body = f"{body}\n\n{tmpl}".strip() if body else tmpl

    if required and normalized_disc:
        if normalized_disc not in body:
            body = f"{body}\n\n---\n{normalized_disc}".strip() if body else normalized_disc
        return body, normalized_disc, True

    return body, normalized_disc, bool(normalized_disc and normalized_disc in body)
