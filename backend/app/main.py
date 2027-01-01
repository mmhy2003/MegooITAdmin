import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import APIRouter, FastAPI

from app.agents.group_rule import router as group_rule_router
from app.agents.router import router as agent_profiles_router
from app.agents.sessions_router import router as agent_sessions_router
from app.agents.socket import router as agent_session_socket_router
from app.alerts.router import alerts_router, server_alerts_router
from app.alerts.router import rules_router as alert_rules_router
from app.approvals.allowlist_router import router as command_allowlist_router
from app.approvals.inbox_socket import router as approvals_inbox_socket_router
from app.approvals.router import router as approvals_router
from app.approvals.sweeper import ApprovalSweeper
from app.audit.router import router as audit_router
from app.auth.router import router as auth_router
from app.checks.router import router as checks_router
from app.core.access_log import hide_search_text_in_access_log
from app.core.config import Settings, get_settings
from app.core.db import SessionLocal
from app.decision.router import router as decision_model_router
from app.desktop.drive import sweep_leftovers
from app.desktop.drive_router import router as drive_router
from app.desktop.router import router as desktop_router
from app.desktop.socket import router as desktop_socket_router
from app.desktop.watch import router as desktop_watch_router
from app.embedding.router import router as embedding_model_router
from app.inventory.router import router as inventory_router
from app.inventory.server_router import router as server_router
from app.kb.facts import FactsLoop
from app.kb.router import router as kb_router
from app.kb.summaries import SummaryLoop
from app.logs.listing_router import router as log_listing_router
from app.logs.router import router as logs_allowlist_router
from app.logs.socket import router as logs_socket_router
from app.logs.views_router import router as log_views_router
from app.metrics.router import router as metrics_router
from app.metrics.socket import router as metrics_socket_router
from app.notify.router import app_address_router as notification_app_address_router
from app.notify.router import channels_router as notification_channels_router
from app.notify.router import email_router as notification_email_router
from app.notify.sender import Sender
from app.processes.actions_router import router as process_actions_router
from app.processes.listing_router import router as process_listing_router
from app.processes.protected_router import router as protected_processes_router
from app.processes.socket import router as processes_socket_router
from app.processes.workload_actions import ActionRefused, refused_response
from app.processes.workload_actions_router import router as workload_actions_router
from app.remote.retention import Sweeper
from app.remote.files_router import router as files_router
from app.remote.router import router as remote_router
from app.remote.sessions import close_stale
from app.remote.terminal import router as terminal_router
from app.remote.watch import router as watch_router
from app.search.router import close_search_client
from app.search.router import router as search_router
from app.users.router import router as users_router
from app.vault import reseal
from app.vault.router import router as secrets_router

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    # Uvicorn sets up its logging before it imports the app, so the filter is there before the first request.
    hide_search_text_in_access_log()
    settings = settings or get_settings()
    # Caddy forwards /api/* unchanged, and nothing is served outside /api, the docs included. The docs are open to
    # anyone who reaches them, so they are served only on request (decision 20).
    docs = settings.api_docs

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # A backend that starts holds no shell: the terminal sessions it left open are closed and recorded first.
        try:
            await close_stale()
        except Exception:
            logger.exception("Could not close the stale terminal sessions")
        # Nor any desktop: the drive folders it left are removed.
        try:
            sweep_leftovers(Path(settings.desktop_drive_dir))
        except Exception:
            logger.exception("Could not remove the leftover drive folders")
        # The sender delivers the events the collector queues. The tests switch it off (NOTIFICATION_SENDER=false).
        task = None
        if settings.notification_sender:
            task = asyncio.create_task(Sender(SessionLocal, settings=settings).run())
        # The sweeper deletes the recordings past their group's retention, at start-up and hourly. The tests switch it
        # off (RECORDING_SWEEPER=false).
        sweeper = None
        if settings.recording_sweeper:
            sweeper = asyncio.create_task(Sweeper().run())
        # The approval sweeper marks the undecided approvals past their time as expired, every 30 seconds. The tests
        # switch it off (APPROVAL_SWEEPER=false).
        approvals = None
        if settings.approval_sweeper:
            approvals = asyncio.create_task(ApprovalSweeper().run())
        # The summaries' loop writes the interaction summary of each agent session that ended, every minute. The tests
        # switch it off (KB_SUMMARIES=false).
        summaries = None
        if settings.kb_summaries:
            summaries = asyncio.create_task(SummaryLoop().run())
        # The facts' loop refreshes the facts of each monitored server's profile, and makes the missing profiles, every
        # five minutes. The tests switch it off (KB_FACTS=false).
        facts = None
        if settings.kb_facts:
            facts = asyncio.create_task(FactsLoop().run())
        # The re-seal rewrites the values still encrypted under AUTH_SECRET_KEY as sealed blobs, once the vault has a
        # master key, then stops. The tests switch it off (VAULT_RESEAL=false) and run it themselves.
        resealer = None
        if settings.vault_reseal:
            resealer = asyncio.create_task(reseal.run())
        try:
            yield
        finally:
            for running in (task, sweeper, approvals, summaries, facts, resealer):
                if running is not None:
                    running.cancel()
                    with suppress(asyncio.CancelledError):
                        await running
            await close_search_client(app)

    app = FastAPI(
        title="MegooITAdmin",
        version=settings.app_version,
        openapi_url="/api/openapi.json" if docs else None,
        docs_url="/api/docs" if docs else None,
        swagger_ui_oauth2_redirect_url="/api/docs/oauth2-redirect" if docs else None,
        redoc_url=None,
        lifespan=lifespan,
    )
    # The parent of every route, so a feature cannot forget the prefix: include feature routers into it.
    api = APIRouter(prefix="/api")

    @api.get("/health")
    async def health() -> dict[str, str]:
        # Liveness only: the entrypoint migrated and set the API role's password before Uvicorn started, so an
        # answer means "migrated and serving".
        return {"status": "ok"}

    api.include_router(auth_router)
    api.include_router(users_router)
    api.include_router(inventory_router)
    api.include_router(logs_allowlist_router)
    api.include_router(protected_processes_router)
    api.include_router(process_actions_router)
    api.include_router(process_listing_router)
    api.include_router(workload_actions_router)
    api.include_router(log_listing_router)
    api.include_router(log_views_router)
    api.include_router(server_router)
    api.include_router(desktop_router)
    api.include_router(checks_router)
    api.include_router(metrics_router)
    api.include_router(metrics_socket_router)
    api.include_router(logs_socket_router)
    api.include_router(processes_socket_router)
    api.include_router(alert_rules_router)
    api.include_router(alerts_router)
    api.include_router(secrets_router)
    api.include_router(kb_router)
    api.include_router(search_router)
    api.include_router(server_alerts_router)
    api.include_router(notification_email_router)
    api.include_router(notification_channels_router)
    api.include_router(notification_app_address_router)
    api.include_router(decision_model_router)
    api.include_router(embedding_model_router)
    api.include_router(agent_profiles_router)
    api.include_router(group_rule_router)
    api.include_router(agent_sessions_router)
    api.include_router(agent_session_socket_router)
    api.include_router(approvals_inbox_socket_router)
    api.include_router(approvals_router)
    api.include_router(command_allowlist_router)
    api.include_router(remote_router)
    api.include_router(files_router)
    api.include_router(drive_router)
    api.include_router(terminal_router)
    api.include_router(watch_router)
    api.include_router(desktop_socket_router)
    api.include_router(desktop_watch_router)
    api.include_router(audit_router)
    app.include_router(api)
    # A refused unit or container action answers 409 with its protected member; its event is already recorded alone.
    app.add_exception_handler(ActionRefused, refused_response)
    return app


app = create_app()
