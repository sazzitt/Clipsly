"""Clipsly v1.2 automated social publishing, OAuth, rights review, and scheduler package."""

from backend.app.services.publishing.config_service import (
    enforce_mandatory_disclaimer,
    get_publishing_config,
    update_publishing_config,
)
from backend.app.services.publishing.metadata_generator import generate_social_metadata_for_clip
from backend.app.services.publishing.oauth_service import (
    complete_oauth_callback,
    disconnect_social_account,
    ensure_valid_access_token,
    get_selected_account,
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
    reconcile_interrupted_publish_jobs,
    regenerate_publish_job_metadata,
    render_burn_in_inline_for_clip,
    serialize_publish_job,
    serialize_publish_target,
    trigger_or_schedule_publish_job,
    update_publish_target,
)
from backend.app.services.publishing.rights_service import (
    RIGHTS_CONFIRMED,
    RIGHTS_UNKNOWN,
    REVIEW_REQUIRED,
    get_clip_rights_review,
    upsert_clip_rights_review,
)
from backend.app.services.publishing.scheduler_service import PublishSchedulerService, publish_scheduler

__all__ = [
    "RIGHTS_CONFIRMED",
    "RIGHTS_UNKNOWN",
    "REVIEW_REQUIRED",
    "PublishSchedulerService",
    "build_manual_publish_package",
    "cancel_publish_job",
    "complete_oauth_callback",
    "disconnect_social_account",
    "enforce_mandatory_disclaimer",
    "ensure_valid_access_token",
    "execute_publish_job",
    "generate_social_metadata_for_clip",
    "get_clip_rights_review",
    "get_publishing_config",
    "get_selected_account",
    "list_social_accounts",
    "prepare_publish_job",
    "publish_scheduler",
    "reconcile_interrupted_publish_jobs",
    "regenerate_publish_job_metadata",
    "render_burn_in_inline_for_clip",
    "serialize_publish_job",
    "serialize_publish_target",
    "serialize_social_account",
    "start_oauth_flow",
    "trigger_or_schedule_publish_job",
    "update_publish_target",
    "update_publishing_config",
    "update_social_account",
    "upsert_clip_rights_review",
]
