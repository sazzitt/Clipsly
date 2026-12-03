"""FastAPI routes for social account OAuth, publishing settings, rights review, and queue."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.api.dependencies import get_database
from backend.app.core.exceptions import NotFoundError
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.publishing import PublishJob, PublishPlatformTarget, SocialAccount
from backend.app.services.publishing.config_service import (
    get_publishing_config,
    update_publishing_config,
)
from backend.app.services.publishing.oauth_service import (
    complete_oauth_callback,
    disconnect_social_account,
    list_social_accounts,
    serialize_social_account,
    start_oauth_flow,
    update_social_account,
)
from backend.app.services.publishing.publish_orchestrator import (
    build_manual_publish_package,
    cancel_publish_job,
    execute_publish_job,
    prepare_publish_job,
    regenerate_publish_job_metadata,
    serialize_publish_job,
    trigger_or_schedule_publish_job,
    update_publish_target,
)
from backend.app.services.publishing.rights_service import (
    get_clip_rights_review,
    upsert_clip_rights_review,
)
from backend.app.services.subtitles.burn_service import resolve_export_disk_path

router = APIRouter(prefix="/publishing", tags=["Publishing"])


class PublishingConfigUpdateRequest(BaseModel):
    auto_publish_enabled: Optional[bool] = None
    youtube_enabled: Optional[bool] = None
    instagram_enabled: Optional[bool] = None
    default_privacy: Optional[str] = None
    made_for_kids: Optional[bool] = None
    channel_description_template: Optional[str] = None
    mandatory_disclaimer: Optional[str] = None
    disclaimer_required: Optional[bool] = None
    youtube_client_id: Optional[str] = None
    youtube_client_secret: Optional[str] = None
    instagram_client_id: Optional[str] = None
    instagram_client_secret: Optional[str] = None


class OAuthStartRequest(BaseModel):
    frontend_origin: Optional[str] = Field(None, max_length=256)


class SocialAccountUpdateRequest(BaseModel):
    is_selected: Optional[bool] = None
    auto_publish_enabled: Optional[bool] = None
    default_privacy: Optional[str] = None
    made_for_kids: Optional[bool] = None
    default_category_id: Optional[str] = None
    description_template: Optional[str] = None
    mandatory_disclaimer: Optional[str] = None
    disclaimer_required: Optional[bool] = None
    temp_media_host_consent: Optional[bool] = None
    temp_media_base_url: Optional[str] = None


class ClipRightsReviewRequest(BaseModel):
    source_ownership: str = Field(..., description="OWN_ORIGINAL | LICENSED_PERMISSION | THIRD_PARTY_COMMENTARY | UNKNOWN")
    user_confirmed_rights: bool = False
    third_party_footage: bool = False
    third_party_music: bool = False
    attribution_notes: Optional[str] = None
    license_notes: Optional[str] = None


class PreparePublishJobRequest(BaseModel):
    clip_id: str = Field(..., min_length=1)
    platforms: Optional[List[str]] = None
    export_job_id: Optional[str] = None
    schedule_mode: str = Field("MANUAL", description="MANUAL | IMMEDIATE | SCHEDULED")
    scheduled_for: Optional[datetime] = None
    ensure_export: bool = False


class RegenerateMetadataRequest(BaseModel):
    platform: Optional[str] = None


class UpdatePublishTargetRequest(BaseModel):
    title: Optional[str] = None
    caption: Optional[str] = None
    description: Optional[str] = None
    hashtags: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    category_id: Optional[str] = None
    privacy_status: Optional[str] = None
    made_for_kids: Optional[bool] = None


class ExecuteOrSchedulePublishRequest(BaseModel):
    mode: str = Field("IMMEDIATE", description="IMMEDIATE | SCHEDULED")
    scheduled_for: Optional[datetime] = None
    platforms: Optional[List[str]] = None
    retry_failed_only: bool = False


async def _serialize_jobs_list(db: AsyncSession, jobs: List[PublishJob]) -> List[Dict[str, Any]]:
    if not jobs:
        return []
    clip_ids = {j.clip_id for j in jobs}
    clips_rows = (await db.execute(select(Clip).where(Clip.id.in_(clip_ids)))).scalars().all()
    clip_map = {c.id: c for c in clips_rows}

    acc_ids = {t.social_account_id for j in jobs for t in (j.targets or []) if t.social_account_id}
    acc_map: Dict[str, SocialAccount] = {}
    if acc_ids:
        acc_rows = (await db.execute(select(SocialAccount).where(SocialAccount.id.in_(acc_ids)))).scalars().all()
        acc_map = {a.id: a for a in acc_rows}

    return [serialize_publish_job(j, clip=clip_map.get(j.clip_id), account_map=acc_map) for j in jobs]


@router.get("/config", summary="Get Publishing Preferences, Disclaimer & OAuth Readiness")
async def get_config_endpoint(db: AsyncSession = Depends(get_database)) -> Dict[str, Any]:
    return await get_publishing_config(db)


@router.put("/config", summary="Update Publishing Preferences, Mandatory Disclaimer & OAuth Credentials")
async def update_config_endpoint(
    payload: PublishingConfigUpdateRequest,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    return await update_publishing_config(db, payload.model_dump(exclude_unset=True))


@router.get("/accounts", summary="List Connected Social Accounts")
async def list_accounts_endpoint(db: AsyncSession = Depends(get_database)) -> Dict[str, Any]:
    accounts = await list_social_accounts(db)
    return {"accounts": accounts}


@router.post("/oauth/{platform}/start", summary="Initiate OAuth 2.0 Authorization URL")
async def start_oauth_endpoint(
    platform: str,
    payload: Optional[OAuthStartRequest] = None,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, str]:
    origin = payload.frontend_origin if payload else None
    return await start_oauth_flow(db, platform, frontend_origin=origin)


@router.get("/oauth/{platform}/callback", summary="Complete OAuth 2.0 Callback")
async def oauth_callback_endpoint(
    platform: str,
    state: str = Query(...),
    code: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    response_format: str = Query("html", alias="format"),
    db: AsyncSession = Depends(get_database),
):
    account = await complete_oauth_callback(db, platform, state=state, code=code, error=error)
    serialized = serialize_social_account(account)
    if response_format == "json":
        return JSONResponse(status_code=200, content={"account": serialized})

    safe_name = (serialized["account_name"] or platform).replace("<", "").replace(">", "")
    safe_status = serialized["status"]
    return HTMLResponse(
        content=(
            "<!doctype html><html><body style='font-family:sans-serif;background:#09090b;color:#f4f4f5;padding:32px'>"
            f"<h2>{platform.capitalize()} OAuth Completed</h2>"
            f"<p>Account: <strong>{safe_name}</strong> ({safe_status})</p>"
            "<p>You may close this window and return to Clipsly Settings.</p>"
            "<script>try{if(window.opener){window.opener.postMessage({type:'CLIPSLY_OAUTH_COMPLETE',platform:'"
            + platform
            + "'},'*');}}catch(e){}</script>"
            "</body></html>"
        ),
        status_code=200,
    )


@router.patch("/accounts/{account_id}", summary="Update Connected Account Preferences & Consent")
async def update_account_endpoint(
    account_id: str,
    payload: SocialAccountUpdateRequest,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    return await update_social_account(db, account_id, payload.model_dump(exclude_unset=True))


@router.delete("/accounts/{account_id}", summary="Disconnect & Revoke Local Social Account Tokens")
async def disconnect_account_endpoint(
    account_id: str,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    return await disconnect_social_account(db, account_id)


@router.get("/clips/{clip_id}/rights", summary="Get Clip Content Rights Checklist Status")
async def get_clip_rights_endpoint(
    clip_id: str,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    return await get_clip_rights_review(db, clip_id)


@router.put("/clips/{clip_id}/rights", summary="Confirm or Update Clip Content Rights Checklist")
async def upsert_clip_rights_endpoint(
    clip_id: str,
    payload: ClipRightsReviewRequest,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    return await upsert_clip_rights_review(db, clip_id, payload.model_dump())


@router.get("/jobs", summary="List Publishing Queue & History Jobs")
async def list_publish_jobs_endpoint(
    clip_id: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    stmt = (
        select(PublishJob)
        .options(selectinload(PublishJob.targets))
        .order_by(PublishJob.created_at.desc())
    )
    if clip_id:
        stmt = stmt.where(PublishJob.clip_id == clip_id)
    if status_filter:
        stmt = stmt.where(PublishJob.overall_status == status_filter.strip().upper())

    jobs = (await db.execute(stmt)).scalars().all()
    return {"jobs": await _serialize_jobs_list(db, jobs)}


@router.post("/jobs", status_code=status.HTTP_201_CREATED, summary="Prepare Social Publishing Draft/Schedule for a Clip")
async def create_publish_job_endpoint(
    payload: PreparePublishJobRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    job = await prepare_publish_job(
        db,
        clip_id=payload.clip_id,
        platforms=payload.platforms,
        export_job_id=payload.export_job_id,
        schedule_mode=payload.schedule_mode,
        scheduled_for=payload.scheduled_for,
        ensure_export=payload.ensure_export,
    )
    if payload.schedule_mode.strip().upper() == "IMMEDIATE" and job.overall_status == "READY":
        background_tasks.add_task(execute_publish_job, job.id)

    items = await _serialize_jobs_list(db, [job])
    return items[0]


@router.get("/jobs/{job_id}", summary="Get Single Publishing Job Status & Platform Metadata")
async def get_publish_job_endpoint(
    job_id: str,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    job = (
        await db.execute(
            select(PublishJob).options(selectinload(PublishJob.targets)).where(PublishJob.id == job_id)
        )
    ).scalar_one_or_none()
    if not job:
        raise NotFoundError(f"PublishJob '{job_id}' not found.")
    return (await _serialize_jobs_list(db, [job]))[0]


@router.post("/jobs/{job_id}/regenerate", summary="Regenerate Context-Grounded Metadata While Preserving Disclaimer")
async def regenerate_metadata_endpoint(
    job_id: str,
    payload: Optional[RegenerateMetadataRequest] = None,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    job = await regenerate_publish_job_metadata(db, job_id, platform=payload.platform if payload else None)
    return (await _serialize_jobs_list(db, [job]))[0]


@router.put("/jobs/{job_id}/targets/{target_id}", summary="Update Platform Metadata & Enforce Mandatory Disclaimer")
async def update_target_endpoint(
    job_id: str,
    target_id: str,
    payload: UpdatePublishTargetRequest,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    job = await update_publish_target(db, job_id, target_id, payload.model_dump(exclude_unset=True))
    return (await _serialize_jobs_list(db, [job]))[0]


@router.post("/jobs/{job_id}/publish", status_code=status.HTTP_202_ACCEPTED, summary="Execute Immediate, Scheduled, or Retry Publish")
async def execute_publish_endpoint(
    job_id: str,
    payload: ExecuteOrSchedulePublishRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    job, run_now = await trigger_or_schedule_publish_job(
        db,
        job_id,
        mode=payload.mode,
        scheduled_for=payload.scheduled_for,
        platforms=payload.platforms,
        retry_failed_only=payload.retry_failed_only,
    )
    if run_now:
        background_tasks.add_task(
            execute_publish_job,
            job.id,
            target_platforms=payload.platforms,
        )
    return (await _serialize_jobs_list(db, [job]))[0]


@router.post("/jobs/{job_id}/cancel", summary="Cancel Pending or Uploading Publishing Job")
async def cancel_publish_endpoint(
    job_id: str,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    job = await cancel_publish_job(db, job_id)
    return (await _serialize_jobs_list(db, [job]))[0]


@router.get("/jobs/{job_id}/manual-package", summary="Get Manual Fallback Export Download & Copy-Ready Captions")
async def manual_package_endpoint(
    job_id: str,
    db: AsyncSession = Depends(get_database),
) -> Dict[str, Any]:
    return await build_manual_publish_package(db, job_id)


@router.get("/temp-media/{token}", summary="Temporary Consent-Gated Media Fetch Endpoint for Instagram Graph API")
async def serve_temp_media_for_instagram(
    token: str,
    db: AsyncSession = Depends(get_database),
):
    target = (
        await db.execute(
            select(PublishPlatformTarget).where(PublishPlatformTarget.temp_media_token == token)
        )
    ).scalar_one_or_none()
    if not target or target.status != "UPLOADING":
        raise NotFoundError("Temporary Instagram media token is invalid or has already been revoked.")

    now = datetime.now(timezone.utc)
    exp = target.temp_media_expires_at
    if exp is not None:
        aware_exp = exp.replace(tzinfo=timezone.utc) if exp.tzinfo is None else exp.astimezone(timezone.utc)
        if aware_exp < now:
            target.temp_media_token = None
            target.temp_media_expires_at = None
            await db.commit()
            raise NotFoundError("Temporary Instagram media token has expired.")

    acc = await db.get(SocialAccount, target.social_account_id) if target.social_account_id else None
    if not acc or not acc.temp_media_host_consent:
        raise NotFoundError("Temporary public media hosting consent is disabled.")

    job = await db.get(PublishJob, target.publish_job_id)
    if not job or not job.export_job_id:
        raise NotFoundError("Associated export MP4 does not exist.")
    export_job = await db.get(ExportJob, job.export_job_id)
    if not export_job:
        raise NotFoundError("Associated export MP4 record not found.")
    mp4_path = resolve_export_disk_path(export_job.output_path)
    if not mp4_path or not mp4_path.exists():
        raise NotFoundError("Exported MP4 file missing on disk.")

    return FileResponse(path=str(mp4_path), media_type="video/mp4", filename=export_job.output_filename)
