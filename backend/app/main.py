from contextlib import asynccontextmanager
from typing import AsyncGenerator
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.app.api.router import api_router
from backend.app.core.config import settings
from backend.app.core.database import AsyncSessionLocal, check_db_connection, engine
from backend.app.core.exception_handlers import register_exception_handlers
from backend.app.core.logging import logger, setup_logging
from backend.app.middleware import (
    CorrelationIdMiddleware,
    LocalhostSecurityMiddleware,
    RequestTimingMiddleware,
)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manages application lifecycle: logging setup, DB validation, and graceful teardown."""
    # Startup sequence
    setup_logging()
    logger.info("Initializing %s v%s in %s mode...", settings.APP_NAME, settings.VERSION, settings.ENVIRONMENT)

    # Validate database connectivity and journal mode
    db_ok = await check_db_connection()
    if db_ok:
        logger.info("Database connection initialized successfully (WAL mode verified).")
        try:
            from backend.app.services.subtitles.burn_service import reconcile_incomplete_exports
            from backend.app.services.queue import reconcile_interrupted_startup_state
            async with AsyncSessionLocal() as recovery_session:
                recovery_summary = await reconcile_incomplete_exports(recovery_session)
                if any(recovery_summary.values()):
                    logger.warning("Startup export reconciliation summary: %s", recovery_summary)
                queue_summary = await reconcile_interrupted_startup_state(recovery_session)
                if any(queue_summary.values()):
                    logger.warning("Startup job reconciliation summary: %s", queue_summary)
        except Exception as exc:
            logger.error("Startup recovery reconciliation failed: %s", exc)
    else:
        logger.error("Database connection failed during startup initialization.")

    # Start sequential background job queue worker (ADR-001) & local publishing scheduler
    from backend.app.services.publishing.scheduler_service import publish_scheduler
    from backend.app.services.queue import job_queue
    await job_queue.start()
    publish_scheduler.start()

    logger.info("Application ready and listening on http://%s:%d", settings.HOST, settings.PORT)

    yield

    # Shutdown sequence
    logger.info("Shutting down %s application cleanly...", settings.APP_NAME)
    from backend.app.services.publishing.scheduler_service import publish_scheduler
    from backend.app.services.queue import job_queue
    from backend.app.services.transcription import model_manager
    await publish_scheduler.stop()
    await job_queue.stop()
    await model_manager.unload_model(force=True)
    await engine.dispose()
    logger.info("Database engine connections disposed.")


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.VERSION,
    description="Clipsly Local-First AI Video Clipper API",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# Register custom exception handlers (standard error envelopes matching docs/05-API.md)
register_exception_handlers(app)

# Middlewares are wrapped so that the last added executes first on incoming requests:
# Incoming: LocalhostSecurity -> CorrelationId -> RequestTiming -> CORS -> Route
# Outgoing: Route -> CORS -> RequestTiming (X-Process-Time-Ms) -> CorrelationId (X-Request-ID) -> LocalhostSecurity
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestTimingMiddleware)
app.add_middleware(CorrelationIdMiddleware)
app.add_middleware(LocalhostSecurityMiddleware)

# Mount all API v1 routes
app.include_router(api_router)


@app.get("/", tags=["Root"])
async def root():
    """Root metadata ping."""
    return JSONResponse(
        content={
            "application": settings.APP_NAME,
            "version": settings.VERSION,
            "docs": "/docs",
            "health": "/api/v1/system/health",
        }
    )


if __name__ == "__main__":
    uvicorn.run(
        "backend.app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
    )
