"""Clipsly v1.2 Social Publishing, OAuth Security, Mandatory Disclaimer, Rights Gate & Scheduler Tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import uuid

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select

from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal, check_db_connection
from backend.app.models.clip import Clip
from backend.app.models.export_job import ExportJob
from backend.app.models.highlight import Highlight
from backend.app.models.publishing import (
    DEFAULT_YOUTUBE_DISCLAIMER,
    ClipRightsReview,
    OAuthStateToken,
    PublishJob,
    PublishPlatformTarget,
    SocialAccount,
)
from backend.app.models.setting import ApplicationSetting
from backend.app.models.subtitle_event import SubtitleEvent
from backend.app.models.subtitle_track import SubtitleTrack
from backend.app.models.transcript import Transcript
from backend.app.models.transcript_segment import TranscriptSegment
from backend.app.models.video import Video
from backend.app.main import app
from backend.app.services.publishing.oauth_service import complete_oauth_callback
from backend.app.services.publishing.publish_orchestrator import (
    execute_publish_job,
    prepare_publish_job,
    reconcile_interrupted_publish_jobs,
)
from backend.app.services.publishing.scheduler_service import PublishSchedulerService
from backend.app.services.publishing.token_crypto import decrypt_secret, encrypt_secret, redact_secrets


_SEEDED_VIDEO_IDS: list[str] = []


@pytest_asyncio.fixture(autouse=True)
async def _clean_publishing_test_state():
    await check_db_connection()
    yield
    async with AsyncSessionLocal() as db:
        await db.execute(delete(PublishPlatformTarget))
        await db.execute(delete(PublishJob))
        await db.execute(delete(ClipRightsReview))
        await db.execute(delete(OAuthStateToken))
        await db.execute(delete(SocialAccount))
        await db.execute(delete(ApplicationSetting).where(ApplicationSetting.key.like("publishing.%")))
        if _SEEDED_VIDEO_IDS:
            await db.execute(delete(Video).where(Video.id.in_(list(_SEEDED_VIDEO_IDS))))
            _SEEDED_VIDEO_IDS.clear()
        await db.commit()


async def _seed_clip_with_export(tmp_path: Path, subtitle_lang: str = "hinglish") -> dict[str, str]:
    v_id = str(uuid.uuid4())
    _SEEDED_VIDEO_IDS.append(v_id)
    c_id = str(uuid.uuid4())
    h_id = str(uuid.uuid4())
    t_id = str(uuid.uuid4())
    tr_id = str(uuid.uuid4())
    e_id = str(uuid.uuid4())

    export_rel = f"storage/exports/test_{c_id[:8]}.mp4"
    export_abs = settings.STORAGE_DIR.parent / export_rel
    export_abs.parent.mkdir(parents=True, exist_ok=True)
    # 5 MiB valid dummy byte stream to exercise multi-chunk YouTube resumable upload (> 4 MiB chunk)
    export_abs.write_bytes(b"\x00\x00\x00\x18ftypmp42" + (b"CLIPDATA" * 655360))

    async with AsyncSessionLocal() as db:
        db.add(
            Video(
                id=v_id,
                filename=f"{v_id}.mp4",
                original_filename="hinglish_demo.mp4",
                file_path=str(tmp_path / f"{v_id}.mp4"),
                file_size_bytes=10240,
                duration_seconds=120.0,
                width=1920,
                height=1080,
                aspect_ratio="16:9",
                fps=30.0,
                video_codec="h264",
                audio_codec="aac",
                status="READY",
            )
        )
        db.add(
            Transcript(
                id=t_id,
                video_id=v_id,
                model_name="base",
                compute_type="int8",
                device="cpu",
                language="hi",
                full_text="Guys, aaj hum local AI coding project build karne wale hain!",
                word_count=10,
                segment_count=1,
                is_active=True,
                status="COMPLETED",
            )
        )
        db.add(
            TranscriptSegment(
                id=str(uuid.uuid4()),
                transcript_id=t_id,
                segment_index=0,
                start_ms=0,
                end_ms=12000,
                text="Guys, aaj hum local AI coding project build karne wale hain!",
                words_json="[]",
            )
        )
        db.add(
            Highlight(
                id=h_id,
                video_id=v_id,
                transcript_id=t_id,
                start_ms=0,
                end_ms=15000,
                duration_ms=15000,
                hook_score=92.0,
                coherence_score=90.0,
                density_score=91.0,
                sentiment_score=93.0,
                composite_score=91.5,
                rank=1,
                category="EDUCATIONAL",
                hook_sentence="Guys, aaj hum AI coding project build karenge!",
                summary="Step-by-step walkthrough building an AI project locally in Hinglish.",
            )
        )
        db.add(
            Clip(
                id=c_id,
                video_id=v_id,
                highlight_id=h_id,
                title="AI Coding Project Demo",
                start_ms=0,
                end_ms=15000,
                duration_ms=15000,
                conversion_mode="BLUR_PAD",
                output_filename=f"test_{c_id[:8]}.mp4",
                output_path=export_rel,
                width=1080,
                height=1920,
                fps=30.0,
                status="COMPLETED",
                subtitle_enabled=True,
                subtitle_style_preset="KARAOKE_AMBER",
            )
        )
        db.add(
            SubtitleTrack(
                id=tr_id,
                clip_id=c_id,
                transcript_id=t_id,
                language=subtitle_lang,
                source_language="hi",
                preset_name="KARAOKE_AMBER",
                is_enabled=True,
                is_active=True,
                compile_status="COMPILED",
            )
        )
        db.add(
            SubtitleEvent(
                id=str(uuid.uuid4()),
                track_id=tr_id,
                sequence_index=0,
                start_ms=0,
                end_ms=4500,
                text="Guys, aaj hum local AI coding project build karne wale hain!",
                original_text="Guys, आज हम local AI coding project build करने वाले हैं!",
                words_json="[]",
            )
        )
        db.add(
            ExportJob(
                id=e_id,
                clip_id=c_id,
                video_id=v_id,
                output_filename=f"test_{c_id[:8]}.mp4",
                output_path=export_rel,
                resolution="1080x1920",
                fps=30.0,
                encoder="libx264",
                file_size_bytes=export_abs.stat().st_size,
                status="COMPLETED",
                progress_percent=100.0,
                completed_at=datetime.now(timezone.utc),
            )
        )
        await db.commit()

    return {"video_id": v_id, "clip_id": c_id, "export_id": e_id, "export_abs": str(export_abs)}


def test_oauth_token_encryption_tamper_detection_and_log_redaction():
    """OAuth refresh tokens are encrypted at rest, tamper-checked, and redacted from logs."""
    refresh = "1//0g_secret_refresh_token_value_12345"
    access = "ya29.a0ARrdaM_secret_access_98765"

    enc = encrypt_secret(refresh)
    assert enc and enc.startswith("v1:")
    assert refresh not in enc
    assert decrypt_secret(enc) == refresh

    # Tampering one byte inside envelope must fail MAC check cleanly
    tampered = enc[:-4] + ("AAAA" if not enc.endswith("AAAA") else "BBBB")
    with pytest.raises(ValueError, match="MAC verification failed"):
        decrypt_secret(tampered)

    noisy_log = f"POST error Authorization: Bearer {access} &refresh_token={refresh}"
    sanitized = redact_secrets(noisy_log, extra_secrets=[refresh, access])
    assert access not in sanitized
    assert refresh not in sanitized
    assert "[REDACTED]" in sanitized


@pytest.mark.asyncio
async def test_oauth_state_validation_pkce_encrypted_storage_and_instagram_eligibility(tmp_path: Path):
    """Covers OAuth state CSRF protection, replay prevention, encrypted token DB storage, and IG Professional check."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Configure OAuth client keys (secret stored encrypted, never returned plaintext)
        cfg_resp = await client.put(
            "/api/v1/publishing/config",
            json={
                "youtube_client_id": "yt-cid-123",
                "youtube_client_secret": "yt-secret-xyz",
                "instagram_client_id": "ig-cid-456",
                "instagram_client_secret": "ig-secret-abc",
            },
        )
        assert cfg_resp.status_code == 200
        cfg_json = cfg_resp.json()
        assert cfg_json["has_youtube_credentials"] is True
        assert cfg_json["has_instagram_credentials"] is True
        assert "yt-secret-xyz" not in json.dumps(cfg_json)
        assert "ig-secret-abc" not in json.dumps(cfg_json)

        # Start YouTube OAuth flow -> returns URL containing PKCE challenge & state
        start_yt = await client.post("/api/v1/publishing/oauth/youtube/start", json={})
        assert start_yt.status_code == 200
        yt_state = start_yt.json()["state"]
        assert "code_challenge=" in start_yt.json()["auth_url"]

        # Complete OAuth callback with mocked Google HTTP endpoints
        def _yt_handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "oauth2.googleapis.com":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "ya29.yt_access_initial",
                        "refresh_token": "1//yt_refresh_persistent",
                        "expires_in": 3600,
                        "scope": "https://www.googleapis.com/auth/youtube.upload",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "UC_CLIPSLY_999",
                            "snippet": {"title": "Clipsly Creator Channel", "customUrl": "@clipslydemo"},
                        }
                    ]
                },
            )

        async with AsyncSessionLocal() as db:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_yt_handler)) as mock_http:
                acc = await complete_oauth_callback(
                    db, "youtube", state=yt_state, code="auth_code_ok", http_client=mock_http
                )
                assert acc.status == "CONNECTED"
                assert acc.external_account_id == "UC_CLIPSLY_999"
                # DB columns MUST hold encrypted tokens, never raw token values
                assert acc.encrypted_refresh_token != "1//yt_refresh_persistent"
                assert acc.encrypted_refresh_token.startswith("v1:")
                assert decrypt_secret(acc.encrypted_refresh_token) == "1//yt_refresh_persistent"

            # Replaying same state token must fail with ConflictError (409)
            replay = await client.get(
                f"/api/v1/publishing/oauth/youtube/callback?state={yt_state}&code=again&format=json"
            )
            assert replay.status_code == 409

        # Serialized /accounts MUST NOT leak any tokens
        accs_resp = await client.get("/api/v1/publishing/accounts")
        assert accs_resp.status_code == 200
        dumped = json.dumps(accs_resp.json())
        assert "1//yt_refresh_persistent" not in dumped
        assert "ya29.yt_access_initial" not in dumped
        assert "encrypted_" not in dumped

        # Instagram PERSONAL consumer account must be flagged INELIGIBLE honestly
        start_ig = await client.post("/api/v1/publishing/oauth/instagram/start", json={})
        ig_state = start_ig.json()["state"]

        def _ig_personal_handler(request: httpx.Request) -> httpx.Response:
            if "oauth/access_token" in str(request.url):
                return httpx.Response(200, json={"access_token": "EAAG_long_personal", "expires_in": 5184000})
            if "/me/accounts" in str(request.url):
                return httpx.Response(200, json={"data": []})
            return httpx.Response(
                200,
                json={"id": "IG_PERS_1", "username": "consumer_user", "account_type": "PERSONAL"},
            )

        async with AsyncSessionLocal() as db:
            async with httpx.AsyncClient(transport=httpx.MockTransport(_ig_personal_handler)) as mock_http:
                ig_acc = await complete_oauth_callback(
                    db, "instagram", state=ig_state, code="ig_code_personal", http_client=mock_http
                )
                assert ig_acc.status == "INELIGIBLE"
                assert "Professional (Business or Creator)" in (ig_acc.last_error or "")


@pytest.mark.asyncio
async def test_mandatory_disclaimer_and_rights_gate_enforcement(tmp_path: Path):
    """Verifies mandatory disclaimer lock and strict blocking when rights are unconfirmed."""
    seeded = await _seed_clip_with_export(tmp_path, subtitle_lang="hinglish")
    clip_id = seeded["clip_id"]

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            # Empty disclaimer cannot be saved
            bad_cfg = await client.put("/api/v1/publishing/config", json={"mandatory_disclaimer": "   "})
            assert bad_cfg.status_code == 422

            custom_disc = "Mandatory Notice: Original creator retains all copyrights. Commentary use only."
            good_cfg = await client.put(
                "/api/v1/publishing/config",
                json={
                    "mandatory_disclaimer": custom_disc,
                    "channel_description_template": "Follow for more Hindi & Hinglish AI coding clips!",
                    "disclaimer_required": True,
                },
            )
            assert good_cfg.status_code == 200

            # Prepare job without confirming rights -> forced REVIEW_REQUIRED
            prep = await client.post(
                "/api/v1/publishing/jobs",
                json={"clip_id": clip_id, "platforms": ["youtube", "instagram"], "schedule_mode": "MANUAL"},
            )
            assert prep.status_code == 201
            job = prep.json()
            assert job["overall_status"] == "REVIEW_REQUIRED"
            yt_target = next(t for t in job["targets"] if t["platform"] == "youtube")
            ig_target = next(t for t in job["targets"] if t["platform"] == "instagram")
            assert custom_disc in (yt_target["description"] or "")
            assert "Follow for more Hindi & Hinglish AI coding clips!" in (yt_target["description"] or "")
            assert yt_target["disclaimer_attached"] is True
            assert "#" in " ".join(ig_target["hashtags"])
            assert "local AI coding project" in (ig_target["caption"] or "") or "AI Coding" in (ig_target["caption"] or "")

            # Attempting to delete mandatory disclaimer via description edit MUST fail with 422
            strip_attempt = await client.put(
                f"/api/v1/publishing/jobs/{job['id']}/targets/{yt_target['id']}",
                json={"description": "Cleaned description with disclaimer deleted."},
            )
            assert strip_attempt.status_code == 422

            # Regenerate preserves mandatory disclaimer
            regen = await client.post(f"/api/v1/publishing/jobs/{job['id']}/regenerate", json={"platform": "youtube"})
            assert regen.status_code == 200
            regen_yt = next(t for t in regen.json()["targets"] if t["platform"] == "youtube")
            assert custom_disc in (regen_yt["description"] or "")
            assert regen_yt["disclaimer_attached"] is True

            # Attempting immediate publish before confirming rights MUST fail (409)
            blocked_pub = await client.post(
                f"/api/v1/publishing/jobs/{job['id']}/publish",
                json={"mode": "IMMEDIATE"},
            )
            assert blocked_pub.status_code == 409

            # Third-party music without clearance notes stays REVIEW_REQUIRED and blocked
            partial_rights = await client.put(
                f"/api/v1/publishing/clips/{clip_id}/rights",
                json={
                    "source_ownership": "THIRD_PARTY_COMMENTARY",
                    "user_confirmed_rights": True,
                    "third_party_footage": False,
                    "third_party_music": True,
                },
            )
            assert partial_rights.status_code == 200
            assert partial_rights.json()["review_status"] == "REVIEW_REQUIRED"

            # Confirm own original content -> transitions to RIGHTS_CONFIRMED
            ok_rights = await client.put(
                f"/api/v1/publishing/clips/{clip_id}/rights",
                json={
                    "source_ownership": "OWN_ORIGINAL",
                    "user_confirmed_rights": True,
                    "third_party_footage": False,
                    "third_party_music": False,
                    "attribution_notes": "Original screen recording & voiceover",
                },
            )
            assert ok_rights.status_code == 200
            assert ok_rights.json()["review_status"] == "RIGHTS_CONFIRMED"
            assert ok_rights.json()["auto_publish_permitted"] is True
    finally:
        Path(seeded["export_abs"]).unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_youtube_upload_refresh_duplicate_guard_instagram_consent_isolation_and_recovery(tmp_path: Path):
    """Full mocked publishing pipeline: token refresh, chunked YouTube upload, duplicate block,
    Instagram consent & temp URL cleanup, failure isolation + retry failed only, scheduler, and startup recovery."""
    seeded = await _seed_clip_with_export(tmp_path, subtitle_lang="hinglish")
    clip_id = seeded["clip_id"]

    try:
        async with AsyncSessionLocal() as db:
            # Configure OAuth client creds
            db.add(ApplicationSetting(key="publishing.youtube_client_id", value="yt-cid", category="PUBLISHING"))
            db.add(ApplicationSetting(key="publishing.youtube_client_secret_enc", value=encrypt_secret("yt-sec") or "", category="PUBLISHING"))

            # Connected YouTube account with EXPIRED access token + valid encrypted refresh token
            yt_acc = SocialAccount(
                id=str(uuid.uuid4()),
                platform="youtube",
                account_name="Clipsly Shorts",
                external_account_id="UC_TEST_01",
                handle="@clipslyshorts",
                account_type="CHANNEL",
                is_selected=True,
                auto_publish_enabled=True,
                status="CONNECTED",
                encrypted_access_token=encrypt_secret("ya29.expired_tok"),
                encrypted_refresh_token=encrypt_secret("1//valid_refresh_tok"),
                token_expires_at=datetime.now(timezone.utc) - timedelta(minutes=10),
                default_privacy="private",
                made_for_kids=False,
                mandatory_disclaimer=DEFAULT_YOUTUBE_DISCLAIMER,
                disclaimer_required=True,
            )
            # Connected Instagram BUSINESS account WITHOUT consent yet (causes isolated IG failure first)
            ig_acc = SocialAccount(
                id=str(uuid.uuid4()),
                platform="instagram",
                account_name="Clipsly IG Biz",
                external_account_id="17841400001",
                handle="@clipsly.biz",
                account_type="BUSINESS",
                is_selected=True,
                auto_publish_enabled=True,
                status="CONNECTED",
                encrypted_access_token=encrypt_secret("EAAG_valid_ig_token"),
                encrypted_refresh_token=encrypt_secret("EAAG_valid_ig_token"),
                token_expires_at=datetime.now(timezone.utc) + timedelta(days=30),
                temp_media_host_consent=False,
                temp_media_base_url=None,
            )
            db.add(yt_acc)
            db.add(ig_acc)
            db.add(
                ClipRightsReview(
                    clip_id=clip_id,
                    video_id=seeded["video_id"],
                    source_ownership="OWN_ORIGINAL",
                    user_confirmed_rights=True,
                    review_status="RIGHTS_CONFIRMED",
                    reviewed_at=datetime.now(timezone.utc),
                )
            )
            await db.commit()

            job = await prepare_publish_job(
                db, clip_id=clip_id, platforms=["youtube", "instagram"], schedule_mode="MANUAL"
            )
            job_id = job.id

        # Track HTTP requests against mocked Google & Meta endpoints
        yt_calls: list[str] = []
        ig_calls: list[str] = []
        captured_temp_url_holder: dict[str, str] = {}

        def _mock_transport(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if "oauth2.googleapis.com/token" in url:
                yt_calls.append("refresh")
                return httpx.Response(200, json={"access_token": "ya29.refreshed_tok", "expires_in": 3600})
            if "upload/youtube/v3/videos" in url and request.method == "POST":
                yt_calls.append("init")
                body = json.loads(request.content.decode("utf-8"))
                assert DEFAULT_YOUTUBE_DISCLAIMER in body["snippet"]["description"]
                assert body["status"]["privacyStatus"] == "private"
                return httpx.Response(200, headers={"Location": "https://www.googleapis.com/upload/youtube/v3/session/abc"})
            if "upload/youtube/v3/session/abc" in url and request.method == "PUT":
                yt_calls.append("put_chunk")
                # Chunk 1 returns 308 Resume Incomplete, Chunk 2 returns 201 Created
                put_count = sum(1 for c in yt_calls if c == "put_chunk")
                if put_count == 1:
                    return httpx.Response(308)
                return httpx.Response(201, json={"id": "YT_VIDEO_XYZ789"})
            if "graph.facebook.com" in url and "/media_publish" in url:
                ig_calls.append("publish")
                return httpx.Response(200, json={"id": "IG_REEL_555"})
            if "graph.facebook.com" in url and "/media" in url and request.method == "POST":
                ig_calls.append("create_container")
                payload = json.loads(request.content.decode("utf-8"))
                captured_temp_url_holder["url"] = payload["video_url"]
                return httpx.Response(200, json={"id": "IG_CONT_111"})
            if "graph.facebook.com" in url and "IG_CONT_111" in url:
                ig_calls.append("poll_status")
                return httpx.Response(200, json={"status_code": "FINISHED"})
            if "graph.facebook.com" in url and "IG_REEL_555" in url:
                ig_calls.append("permalink")
                return httpx.Response(200, json={"permalink": "https://www.instagram.com/reel/IG_REEL_555/"})
            return httpx.Response(404)

        # 1. Execute job: YouTube MUST succeed (refresh + 2 resumable chunks) while Instagram MUST isolate failure
        async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport)) as mock_http:
            res1 = await execute_publish_job(job_id, http_client=mock_http)
        assert res1 is not None
        by_plat1 = {t.platform: t for t in res1.targets}
        assert by_plat1["youtube"].status == "PUBLISHED"
        assert by_plat1["youtube"].external_media_id == "YT_VIDEO_XYZ789"
        assert by_plat1["youtube"].external_url == "https://youtube.com/shorts/YT_VIDEO_XYZ789"
        assert by_plat1["youtube"].attempt_count == 1
        assert yt_calls == ["refresh", "init", "put_chunk", "put_chunk"]

        assert by_plat1["instagram"].status == "FAILED"
        assert "consent" in (by_plat1["instagram"].error_message or "").lower()
        assert ig_calls == []  # Zero IG calls made without user HTTPS consent!

        # 2. Verify duplicate YouTube upload is blocked cleanly on a new job for the same clip & channel
        async with AsyncSessionLocal() as db:
            dup_job = await prepare_publish_job(db, clip_id=clip_id, platforms=["youtube"], schedule_mode="MANUAL")
            dup_job_id = dup_job.id
        async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport)) as mock_http:
            dup_res = await execute_publish_job(dup_job_id, http_client=mock_http)
        assert dup_res.targets[0].status == "FAILED"
        assert "duplicate" in (dup_res.targets[0].error_message or "").lower()

        # 3. Enable Instagram explicit HTTPS consent -> retry ONLY failed Instagram on original job (YT attempt_count stays 1!)
        async with AsyncSessionLocal() as db:
            ig_row = (await db.execute(select(SocialAccount).where(SocialAccount.platform == "instagram"))).scalar_one()
            ig_row.temp_media_host_consent = True
            ig_row.temp_media_base_url = "https://clipsly-tunnel.example.com"
            await db.commit()

        async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport)) as mock_http:
            res2 = await execute_publish_job(job_id, target_platforms=["instagram"], http_client=mock_http)
        by_plat2 = {t.platform: t for t in res2.targets}
        assert res2.overall_status == "PUBLISHED"
        assert by_plat2["youtube"].attempt_count == 1  # Not duplicated!
        assert by_plat2["instagram"].status == "PUBLISHED"
        assert by_plat2["instagram"].external_media_id == "IG_REEL_555"
        assert by_plat2["instagram"].external_url == "https://www.instagram.com/reel/IG_REEL_555/"
        assert ig_calls == ["create_container", "poll_status", "publish", "permalink"]
        # Temp token revoked immediately after publish!
        assert by_plat2["instagram"].temp_media_token is None
        token_slug = captured_temp_url_holder["url"].rsplit("/", 1)[-1]
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
            revoked_fetch = await client.get(f"/api/v1/publishing/temp-media/{token_slug}")
            assert revoked_fetch.status_code == 404

            # Manual package endpoint returns download URL & copy-ready captions
            pkg = await client.get(f"/api/v1/publishing/jobs/{job_id}/manual-package")
            assert pkg.status_code == 200
            assert pkg.json()["download_url"] == f"/api/v1/exports/{seeded['export_id']}/download"

        # 4. Scheduler due job execution + startup crash recovery test
        async with AsyncSessionLocal() as db:
            # Create a due SCHEDULED job for a fresh clip scenario using allow_duplicate via direct scheduler run
            sched_job = await prepare_publish_job(db, clip_id=clip_id, platforms=["instagram"], schedule_mode="MANUAL")
            sched_job.overall_status = "SCHEDULED"
            sched_job.scheduled_for = datetime.now(timezone.utc) - timedelta(seconds=5)
            sched_job.targets[0].status = "SCHEDULED"
            sched_job_id = sched_job.id

            # Also simulate an interrupted UPLOADING job with a dangling temp token
            crashed_job = PublishJob(
                clip_id=clip_id,
                video_id=seeded["video_id"],
                overall_status="UPLOADING",
                schedule_mode="IMMEDIATE",
                rights_status_snapshot="RIGHTS_CONFIRMED",
            )
            db.add(crashed_job)
            await db.flush()
            db.add(
                PublishPlatformTarget(
                    publish_job_id=crashed_job.id,
                    platform="youtube",
                    status="PUBLISHED",
                    external_media_id="KEEP_ME_SAFE",
                    disclaimer_attached=True,
                )
            )
            db.add(
                PublishPlatformTarget(
                    publish_job_id=crashed_job.id,
                    platform="instagram",
                    status="UPLOADING",
                    temp_media_token="dangling_secret_tok",
                    temp_media_expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
                )
            )
            await db.commit()

            rec_summary = await reconcile_interrupted_publish_jobs(db)
            assert rec_summary["reconciled_publish_jobs"] >= 1
            assert rec_summary["recovered_publish_targets"] >= 1
            await db.refresh(crashed_job)
            reloaded_crashed = (
                await db.execute(select(PublishPlatformTarget).where(PublishPlatformTarget.publish_job_id == crashed_job.id))
            ).scalars().all()
            crashed_by_p = {t.platform: t for t in reloaded_crashed}
            assert crashed_by_p["youtube"].status == "PUBLISHED"  # Preserved!
            assert crashed_by_p["instagram"].status == "FAILED"
            assert crashed_by_p["instagram"].temp_media_token is None  # Revoked!

        # Run scheduler poll pass -> picks up due sched_job cleanly
        sched = PublishSchedulerService(poll_interval_seconds=60.0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport)) as mock_http:
            ran = await sched.process_due_jobs(http_client=mock_http)
        assert sched_job_id in ran
    finally:
        Path(seeded["export_abs"]).unlink(missing_ok=True)
