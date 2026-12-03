"""Local persistent background scheduler for scheduled social publishing jobs.

Important: Scheduled publishing runs inside the local Clipsly FastAPI process
and requires your computer and Clipsly to remain running when scheduled_for arrives.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from backend.app.core.database import AsyncSessionLocal
from backend.app.models.publishing import ClipRightsReview, PublishJob
from backend.app.services.publishing.publish_orchestrator import (
    ACTIVE_PUBLISH_JOB_IDS,
    compute_overall_publish_status,
    execute_publish_job,
)
from backend.app.services.publishing.rights_service import RIGHTS_CONFIRMED, RIGHTS_UNKNOWN

logger = logging.getLogger("clipsly.publishing.scheduler")


class PublishSchedulerService:
    """Polls SQLite for due SCHEDULED PublishJobs and executes them sequentially/cleanly."""

    def __init__(self, poll_interval_seconds: float = 10.0) -> None:
        self.poll_interval_seconds = poll_interval_seconds
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._running_tasks: set[asyncio.Task] = set()

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="clipsly-publish-scheduler")
        logger.info("Local publishing scheduler started (poll=%.1fs).", self.poll_interval_seconds)

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        for t in list(self._running_tasks):
            if not t.done():
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        self._running_tasks.clear()
        logger.info("Local publishing scheduler stopped.")

    async def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.process_due_jobs()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Publishing scheduler cycle error: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval_seconds)
            except asyncio.TimeoutError:
                continue

    async def process_due_jobs(self, session_factory=None, http_client=None) -> List[str]:
        """Finds all SCHEDULED jobs whose scheduled_for <= now UTC and executes them."""
        factory = session_factory or AsyncSessionLocal
        now = datetime.now(timezone.utc)
        due_ids: List[str] = []

        async with factory() as db:
            stmt = (
                select(PublishJob)
                .options(selectinload(PublishJob.targets))
                .where(
                    PublishJob.overall_status == "SCHEDULED",
                    PublishJob.scheduled_for.is_not(None),
                    PublishJob.scheduled_for <= now,
                )
                .order_by(PublishJob.scheduled_for.asc())
            )
            due_jobs = (await db.execute(stmt)).scalars().all()

            for job in due_jobs:
                if job.id in ACTIVE_PUBLISH_JOB_IDS:
                    continue
                rights = (
                    await db.execute(select(ClipRightsReview).where(ClipRightsReview.clip_id == job.clip_id))
                ).scalar_one_or_none()
                if not rights or rights.review_status != RIGHTS_CONFIRMED or not rights.user_confirmed_rights:
                    job.rights_status_snapshot = rights.review_status if rights else RIGHTS_UNKNOWN
                    for t in job.targets:
                        if t.status != "PUBLISHED":
                            t.status = "REVIEW_REQUIRED"
                            t.error_message = "Scheduled publish paused: confirm Content Rights Checklist."
                    job.overall_status = compute_overall_publish_status(job.targets)
                    await db.commit()
                    continue

                due_ids.append(job.id)

        executed_ids: List[str] = []
        for jid in due_ids:
            await execute_publish_job(jid, session_factory=factory, http_client=http_client)
            executed_ids.append(jid)
        return executed_ids


publish_scheduler = PublishSchedulerService(poll_interval_seconds=10.0)
