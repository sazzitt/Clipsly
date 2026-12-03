"""Official OAuth 2.0 flow management, encrypted token persistence, and refresh logic.

Supports YouTube Data API v3 (Google OAuth 2.0 + PKCE) and Instagram
Professional Publishing (Meta/Instagram OAuth 2.0). Never stores user passwords
and redacts all secrets before persisting error messages or logging.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import secrets
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.exceptions import ConflictError, NotFoundError, ValidationError
from backend.app.models.publishing import (
    DEFAULT_YOUTUBE_DISCLAIMER,
    OAuthStateToken,
    SocialAccount,
)
from backend.app.services.publishing.config_service import (
    get_oauth_client_credentials,
    get_publishing_config,
)
from backend.app.services.publishing.token_crypto import (
    decrypt_secret,
    encrypt_secret,
    redact_secrets,
)

logger = logging.getLogger("clipsly.publishing.oauth")

YOUTUBE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
YOUTUBE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
YOUTUBE_CHANNELS_ENDPOINT = "https://www.googleapis.com/youtube/v3/channels"
YOUTUBE_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]

META_AUTH_ENDPOINT = "https://www.facebook.com/v20.0/dialog/oauth"
META_TOKEN_ENDPOINT = "https://graph.facebook.com/v20.0/oauth/access_token"
META_GRAPH_BASE = "https://graph.facebook.com/v20.0"
INSTAGRAM_SCOPES = [
    "instagram_basic",
    "instagram_content_publish",
    "pages_show_list",
]

ELIGIBLE_IG_ACCOUNT_TYPES = {"BUSINESS", "CREATOR", "MEDIA_CREATOR"}


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def serialize_social_account(account: SocialAccount) -> Dict[str, Any]:
    """Serializes SocialAccount cleanly WITHOUT exposing encrypted or decrypted tokens."""
    scopes: List[str] = []
    try:
        scopes = json.loads(account.scopes_json or "[]")
    except Exception:
        scopes = []
    return {
        "id": account.id,
        "platform": account.platform,
        "account_name": account.account_name,
        "external_account_id": account.external_account_id,
        "handle": account.handle,
        "account_type": account.account_type,
        "is_selected": account.is_selected,
        "auto_publish_enabled": account.auto_publish_enabled,
        "status": account.status,
        "has_refresh_token": bool(account.encrypted_refresh_token),
        "token_expires_at": account.token_expires_at.isoformat() if account.token_expires_at else None,
        "scopes": scopes,
        "default_privacy": account.default_privacy,
        "made_for_kids": account.made_for_kids,
        "default_category_id": account.default_category_id,
        "description_template": account.description_template,
        "mandatory_disclaimer": account.mandatory_disclaimer,
        "disclaimer_required": account.disclaimer_required,
        "temp_media_host_consent": account.temp_media_host_consent,
        "temp_media_base_url": account.temp_media_base_url,
        "last_error": redact_secrets(account.last_error) if account.last_error else None,
        "created_at": account.created_at.isoformat() if account.created_at else None,
        "updated_at": account.updated_at.isoformat() if account.updated_at else None,
    }


async def start_oauth_flow(
    db: AsyncSession,
    platform: str,
    frontend_origin: Optional[str] = None,
) -> Dict[str, str]:
    """Generates a single-use CSRF state + PKCE challenge and returns the official OAuth URL."""
    plat = platform.strip().lower()
    if plat not in {"youtube", "instagram"}:
        raise ValidationError(f"Unsupported platform '{platform}'. Choose youtube or instagram.")

    client_id, client_secret, redirect_uri = await get_oauth_client_credentials(db, plat)
    if not client_id or not client_secret:
        raise ValidationError(
            f"{plat.capitalize()} OAuth client credentials are not configured. "
            f"Configure {plat.upper()}_CLIENT_ID and {plat.upper()}_CLIENT_SECRET in Settings or .env before connecting."
        )

    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    expires_at = _utcnow() + timedelta(minutes=15)

    state_row = OAuthStateToken(
        state=state,
        platform=plat,
        code_verifier=verifier,
        redirect_uri=redirect_uri,
        frontend_origin=frontend_origin,
        expires_at=expires_at,
        used=False,
    )
    db.add(state_row)
    await db.commit()

    if plat == "youtube":
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(YOUTUBE_SCOPES),
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
            "state": state,
            "code_challenge": _pkce_challenge(verifier),
            "code_challenge_method": "S256",
        }
        auth_url = f"{YOUTUBE_AUTH_ENDPOINT}?{urlencode(params)}"
    else:
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": ",".join(INSTAGRAM_SCOPES),
            "state": state,
        }
        auth_url = f"{META_AUTH_ENDPOINT}?{urlencode(params)}"

    return {"platform": plat, "state": state, "auth_url": auth_url, "expires_at": expires_at.isoformat()}


async def _upsert_connected_account(
    db: AsyncSession,
    *,
    platform: str,
    external_account_id: str,
    account_name: str,
    handle: Optional[str],
    account_type: str,
    status_val: str,
    access_token: str,
    refresh_token: Optional[str],
    expires_in: Optional[int],
    scopes: List[str],
    last_error: Optional[str] = None,
) -> SocialAccount:
    config = await get_publishing_config(db)
    expires_at = _utcnow() + timedelta(seconds=max(60, int(expires_in or 3600)))

    stmt = select(SocialAccount).where(
        SocialAccount.platform == platform,
        SocialAccount.external_account_id == external_account_id,
    )
    existing = (await db.execute(stmt)).scalar_one_or_none()

    # Deselect older sibling accounts on this platform if this one becomes connected
    if status_val == "CONNECTED":
        siblings = (
            await db.execute(select(SocialAccount).where(SocialAccount.platform == platform))
        ).scalars().all()
        for sib in siblings:
            if sib.external_account_id != external_account_id:
                sib.is_selected = False

    if existing:
        existing.account_name = account_name
        existing.handle = handle
        existing.account_type = account_type
        existing.status = status_val
        existing.is_selected = status_val == "CONNECTED"
        existing.encrypted_access_token = encrypt_secret(access_token)
        if refresh_token:
            existing.encrypted_refresh_token = encrypt_secret(refresh_token)
        existing.token_expires_at = expires_at
        existing.scopes_json = json.dumps(scopes)
        existing.last_error = redact_secrets(last_error, [access_token, refresh_token]) if last_error else None
        account = existing
    else:
        account = SocialAccount(
            platform=platform,
            external_account_id=external_account_id,
            account_name=account_name,
            handle=handle,
            account_type=account_type,
            status=status_val,
            is_selected=status_val == "CONNECTED",
            auto_publish_enabled=status_val == "CONNECTED",
            encrypted_access_token=encrypt_secret(access_token),
            encrypted_refresh_token=encrypt_secret(refresh_token) if refresh_token else None,
            token_expires_at=expires_at,
            scopes_json=json.dumps(scopes),
            default_privacy=config.get("default_privacy", "private"),
            made_for_kids=bool(config.get("made_for_kids", False)),
            default_category_id="22",
            description_template=config.get("channel_description_template", ""),
            mandatory_disclaimer=config.get("mandatory_disclaimer", DEFAULT_YOUTUBE_DISCLAIMER),
            disclaimer_required=bool(config.get("disclaimer_required", True)),
            last_error=redact_secrets(last_error, [access_token, refresh_token]) if last_error else None,
        )
        db.add(account)

    await db.commit()
    await db.refresh(account)
    return account


async def complete_oauth_callback(
    db: AsyncSession,
    platform: str,
    state: str,
    code: Optional[str] = None,
    error: Optional[str] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> SocialAccount:
    """Validates CSRF/PKCE state token, exchanges OAuth code, verifies eligibility, and encrypts tokens."""
    plat = platform.strip().lower()
    if error:
        raise ValidationError(f"OAuth authorization declined or failed on {plat}: {redact_secrets(error)}")

    state_row = await db.get(OAuthStateToken, state)
    if not state_row or state_row.platform != plat:
        raise ValidationError("Invalid or mismatched OAuth state token.")
    if state_row.used:
        raise ConflictError("OAuth state token has already been used.")
    exp = _as_aware_utc(state_row.expires_at)
    if exp and exp < _utcnow():
        raise ValidationError("OAuth state token expired. Please restart connection.")
    if not code or not code.strip():
        raise ValidationError("Missing authorization code in OAuth callback.")

    # Mark state consumed before remote network calls to prevent replay races
    state_row.used = True
    await db.commit()

    client_id, client_secret, redirect_uri = await get_oauth_client_credentials(db, plat)
    if not client_id or not client_secret:
        raise ValidationError(f"{plat.capitalize()} OAuth client credentials are not configured.")

    close_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        if plat == "youtube":
            tok_resp = await client.post(
                YOUTUBE_TOKEN_ENDPOINT,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code": code.strip(),
                    "code_verifier": state_row.code_verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": state_row.redirect_uri or redirect_uri,
                },
            )
            if tok_resp.status_code >= 400:
                msg = redact_secrets(tok_resp.text, [client_secret, code])
                raise ValidationError(f"YouTube OAuth token exchange failed ({tok_resp.status_code}): {msg}")

            tok_json = tok_resp.json()
            access_token = tok_json.get("access_token") or ""
            refresh_token = tok_json.get("refresh_token")
            expires_in = int(tok_json.get("expires_in") or 3600)
            scopes = (tok_json.get("scope") or "").split() or YOUTUBE_SCOPES
            if not access_token:
                raise ValidationError("YouTube OAuth response did not include an access_token.")

            ch_resp = await client.get(
                YOUTUBE_CHANNELS_ENDPOINT,
                params={"part": "snippet", "mine": "true"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if ch_resp.status_code >= 400:
                msg = redact_secrets(ch_resp.text, [access_token, refresh_token, client_secret])
                raise ValidationError(f"Failed retrieving YouTube channel profile ({ch_resp.status_code}): {msg}")
            items = ch_resp.json().get("items") or []
            if not items:
                raise ValidationError("Authenticated Google account has no YouTube channel configured.")

            ch = items[0]
            snippet = ch.get("snippet") or {}
            channel_id = ch["id"]
            channel_title = snippet.get("title") or f"YouTube Channel {channel_id}"
            handle = snippet.get("customUrl") or channel_title

            logger.info("Connected YouTube channel external_id=%s (%s)", channel_id, channel_title)
            return await _upsert_connected_account(
                db,
                platform="youtube",
                external_account_id=channel_id,
                account_name=channel_title,
                handle=handle,
                account_type="CHANNEL",
                status_val="CONNECTED",
                access_token=access_token,
                refresh_token=refresh_token,
                expires_in=expires_in,
                scopes=scopes,
            )

        # Instagram / Meta OAuth flow
        tok_resp = await client.get(
            META_TOKEN_ENDPOINT,
            params={
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": state_row.redirect_uri or redirect_uri,
                "code": code.strip(),
            },
        )
        if tok_resp.status_code >= 400:
            msg = redact_secrets(tok_resp.text, [client_secret, code])
            raise ValidationError(f"Instagram/Meta OAuth token exchange failed ({tok_resp.status_code}): {msg}")

        tok_json = tok_resp.json()
        short_token = tok_json.get("access_token") or ""
        if not short_token:
            raise ValidationError("Meta OAuth response did not include an access_token.")

        # Exchange short-lived token for long-lived (~60 day) user token
        long_token = short_token
        expires_in = int(tok_json.get("expires_in") or 3600)
        ll_resp = await client.get(
            META_TOKEN_ENDPOINT,
            params={
                "grant_type": "fb_exchange_token",
                "client_id": client_id,
                "client_secret": client_secret,
                "fb_exchange_token": short_token,
            },
        )
        if ll_resp.status_code == 200 and ll_resp.json().get("access_token"):
            ll_json = ll_resp.json()
            long_token = ll_json["access_token"]
            expires_in = int(ll_json.get("expires_in") or 5184000)

        # Inspect connected Instagram Business/Creator accounts via Pages API
        pages_resp = await client.get(
            f"{META_GRAPH_BASE}/me/accounts",
            params={
                "fields": "id,name,instagram_business_account{id,username,name,account_type}",
                "access_token": long_token,
            },
        )
        ig_profile: Optional[Dict[str, Any]] = None
        if pages_resp.status_code == 200:
            for page in pages_resp.json().get("data") or []:
                biz = page.get("instagram_business_account")
                if biz and biz.get("id"):
                    ig_profile = biz
                    break

        if ig_profile is None:
            # Direct /me fallback for Instagram Business Login tokens
            me_resp = await client.get(
                f"{META_GRAPH_BASE}/me",
                params={"fields": "id,username,name,account_type", "access_token": long_token},
            )
            if me_resp.status_code == 200:
                ig_profile = me_resp.json()

        if not ig_profile or not ig_profile.get("id"):
            raise ValidationError(
                "No Instagram Professional (Business or Creator) account linked to your Meta login was found."
            )

        ig_id = str(ig_profile["id"])
        username = ig_profile.get("username") or ig_profile.get("name") or ig_id
        account_type = str(ig_profile.get("account_type") or "BUSINESS").upper()
        is_eligible = account_type in ELIGIBLE_IG_ACCOUNT_TYPES
        err_msg = None if is_eligible else (
            f"Instagram account @{username} has type '{account_type}'. Official Instagram Content Publishing API "
            "requires an Instagram Professional (Business or Creator) account."
        )

        logger.info("Connected Instagram account external_id=%s type=%s eligible=%s", ig_id, account_type, is_eligible)
        return await _upsert_connected_account(
            db,
            platform="instagram",
            external_account_id=ig_id,
            account_name=ig_profile.get("name") or f"@{username}",
            handle=f"@{username.lstrip('@')}",
            account_type=account_type,
            status_val="CONNECTED" if is_eligible else "INELIGIBLE",
            access_token=long_token,
            # Store long-lived exchange token encrypted in refresh slot as well so refresh works cleanly
            refresh_token=long_token,
            expires_in=expires_in,
            scopes=INSTAGRAM_SCOPES,
            last_error=err_msg,
        )
    finally:
        if close_client:
            await client.aclose()


async def ensure_valid_access_token(
    db: AsyncSession,
    account: SocialAccount,
    force_refresh: bool = False,
    http_client: Optional[httpx.AsyncClient] = None,
) -> str:
    """Decrypts active access token or refreshes it via encrypted refresh token when expired."""
    if account.status == "DISCONNECTED":
        raise ValidationError(f"{account.platform.capitalize()} account '{account.account_name}' is disconnected.")
    if account.platform == "instagram" and account.status == "INELIGIBLE":
        raise ValidationError(
            account.last_error
            or "Instagram Professional (Business or Creator) account is required for API publishing."
        )

    access_token = decrypt_secret(account.encrypted_access_token) if account.encrypted_access_token else ""
    refresh_token = decrypt_secret(account.encrypted_refresh_token) if account.encrypted_refresh_token else ""
    exp = _as_aware_utc(account.token_expires_at)
    needs_refresh = force_refresh or not access_token or (exp is not None and exp <= _utcnow() + timedelta(seconds=120))

    if not needs_refresh and access_token:
        return access_token

    if not refresh_token:
        account.status = "EXPIRED"
        account.last_error = f"{account.platform.capitalize()} access token expired and no refresh token is stored. Re-authenticate."
        await db.commit()
        raise ValidationError(account.last_error)

    client_id, client_secret, _ = await get_oauth_client_credentials(db, account.platform)
    close_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0)
    try:
        if account.platform == "youtube":
            if not client_id or not client_secret:
                raise ValidationError("YouTube OAuth client credentials missing; cannot refresh access token.")
            resp = await client.post(
                YOUTUBE_TOKEN_ENDPOINT,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            if resp.status_code >= 400:
                safe_err = redact_secrets(resp.text, [refresh_token, client_secret])
                account.status = "EXPIRED"
                account.last_error = f"YouTube token refresh failed ({resp.status_code}): {safe_err}"
                await db.commit()
                raise ValidationError(account.last_error)
            data = resp.json()
            new_access = data.get("access_token") or ""
            if not new_access:
                account.status = "EXPIRED"
                account.last_error = "YouTube refresh response omitted access_token."
                await db.commit()
                raise ValidationError(account.last_error)
            account.encrypted_access_token = encrypt_secret(new_access)
            if data.get("refresh_token"):
                account.encrypted_refresh_token = encrypt_secret(data["refresh_token"])
            account.token_expires_at = _utcnow() + timedelta(seconds=int(data.get("expires_in") or 3600))
            account.status = "CONNECTED"
            account.last_error = None
            await db.commit()
            return new_access

        # Instagram / Meta long-lived refresh
        if not client_id or not client_secret:
            raise ValidationError("Instagram OAuth client credentials missing; cannot refresh token.")
        resp = await client.get(
            META_TOKEN_ENDPOINT,
            params={
                "grant_type": "fb_exchange_token",
                "client_id": client_id,
                "client_secret": client_secret,
                "fb_exchange_token": refresh_token,
            },
        )
        if resp.status_code >= 400:
            safe_err = redact_secrets(resp.text, [refresh_token, client_secret])
            account.status = "EXPIRED"
            account.last_error = f"Instagram token refresh failed ({resp.status_code}): {safe_err}"
            await db.commit()
            raise ValidationError(account.last_error)
        data = resp.json()
        new_access = data.get("access_token") or ""
        if not new_access:
            account.status = "EXPIRED"
            account.last_error = "Instagram refresh response omitted access_token."
            await db.commit()
            raise ValidationError(account.last_error)
        account.encrypted_access_token = encrypt_secret(new_access)
        account.encrypted_refresh_token = encrypt_secret(new_access)
        account.token_expires_at = _utcnow() + timedelta(seconds=int(data.get("expires_in") or 5184000))
        account.status = "CONNECTED"
        account.last_error = None
        await db.commit()
        return new_access
    finally:
        if close_client:
            await client.aclose()


async def list_social_accounts(db: AsyncSession) -> List[Dict[str, Any]]:
    rows = (
        await db.execute(select(SocialAccount).order_by(SocialAccount.platform.asc(), SocialAccount.created_at.desc()))
    ).scalars().all()
    return [serialize_social_account(r) for r in rows]


async def get_selected_account(db: AsyncSession, platform: str) -> Optional[SocialAccount]:
    plat = platform.strip().lower()
    rows = (
        await db.execute(
            select(SocialAccount)
            .where(SocialAccount.platform == plat, SocialAccount.status != "DISCONNECTED")
            .order_by(SocialAccount.is_selected.desc(), SocialAccount.updated_at.desc())
        )
    ).scalars().all()
    return rows[0] if rows else None


async def update_social_account(db: AsyncSession, account_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    account = await db.get(SocialAccount, account_id)
    if not account:
        raise NotFoundError(f"Social account '{account_id}' not found.")

    if "is_selected" in payload and payload["is_selected"] is True:
        siblings = (
            await db.execute(select(SocialAccount).where(SocialAccount.platform == account.platform))
        ).scalars().all()
        for sib in siblings:
            sib.is_selected = sib.id == account.id

    if "auto_publish_enabled" in payload and payload["auto_publish_enabled"] is not None:
        account.auto_publish_enabled = bool(payload["auto_publish_enabled"])

    if "default_privacy" in payload and payload["default_privacy"] is not None:
        priv = str(payload["default_privacy"]).strip().lower()
        if priv not in {"private", "unlisted", "public"}:
            raise ValidationError("default_privacy must be private, unlisted, or public.")
        account.default_privacy = priv

    if "made_for_kids" in payload and payload["made_for_kids"] is not None:
        account.made_for_kids = bool(payload["made_for_kids"])

    if "default_category_id" in payload and payload["default_category_id"] is not None:
        account.default_category_id = str(payload["default_category_id"]).strip() or "22"

    if "description_template" in payload and payload["description_template"] is not None:
        account.description_template = str(payload["description_template"]).strip()

    if "mandatory_disclaimer" in payload and payload["mandatory_disclaimer"] is not None:
        cleaned = str(payload["mandatory_disclaimer"]).strip()
        if account.disclaimer_required and not cleaned:
            raise ValidationError("Mandatory channel disclaimer cannot be emptied while required.")
        account.mandatory_disclaimer = cleaned

    if "disclaimer_required" in payload and payload["disclaimer_required"] is not None:
        account.disclaimer_required = bool(payload["disclaimer_required"])

    if "temp_media_host_consent" in payload and payload["temp_media_host_consent"] is not None:
        account.temp_media_host_consent = bool(payload["temp_media_host_consent"])

    if "temp_media_base_url" in payload:
        raw_url = (payload["temp_media_base_url"] or "").strip()
        if raw_url and not raw_url.startswith("https://"):
            raise ValidationError(
                "Instagram temporary media base URL must be a publicly reachable HTTPS URL (https://...)."
            )
        account.temp_media_base_url = raw_url or None

    await db.commit()
    await db.refresh(account)
    return serialize_social_account(account)


async def disconnect_social_account(db: AsyncSession, account_id: str) -> Dict[str, Any]:
    account = await db.get(SocialAccount, account_id)
    if not account:
        raise NotFoundError(f"Social account '{account_id}' not found.")

    account.status = "DISCONNECTED"
    account.is_selected = False
    account.auto_publish_enabled = False
    account.encrypted_access_token = None
    account.encrypted_refresh_token = None
    account.token_expires_at = None
    account.last_error = None
    await db.commit()
    await db.refresh(account)
    return serialize_social_account(account)
