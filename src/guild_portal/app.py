"""Guild platform application factory."""

import asyncio
import logging
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable

import asyncpg
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from guild_portal.config import get_settings
from sv_common.config_cache import set_site_config, get_site_config, set_app_url, set_program_name
from sv_common.db.engine import get_engine, get_session_factory
from sv_common.db.seed import seed_ranks

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)s %(levelname)s %(message)s",
)
# Surface discord.py logs at WARNING and above in production
logging.getLogger("discord").setLevel(logging.WARNING)
logging.getLogger("discord.gateway").setLevel(logging.INFO)

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"

# ---------------------------------------------------------------------------
# Rate limiter (in-process, simple sliding window)
# ---------------------------------------------------------------------------

# Maps IP → list of timestamps of recent requests
_rate_limit_store: dict[str, list[float]] = defaultdict(list)
_RATE_LIMIT_MAX = 10       # max attempts
_RATE_LIMIT_WINDOW = 60    # seconds


def _check_rate_limit(ip: str) -> bool:
    """Return True if the request is allowed, False if rate-limited."""
    now = time.monotonic()
    window_start = now - _RATE_LIMIT_WINDOW
    hits = _rate_limit_store[ip]
    # Remove entries outside the window
    hits[:] = [t for t in hits if t >= window_start]
    if len(hits) >= _RATE_LIMIT_MAX:
        return False
    hits.append(now)
    return True


# ---------------------------------------------------------------------------
# Security headers middleware
# ---------------------------------------------------------------------------


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds standard security headers to every response."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        response = await call_next(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' https://wow.zamimg.com; "
                "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://wow.zamimg.com; "
                "font-src 'self' https://fonts.gstatic.com; "
                "img-src 'self' https://drive.google.com https://lh3.googleusercontent.com "
                "https://wow.zamimg.com https://render.worldofwarcraft.com data:; "
                "connect-src 'self' https://nether.wowhead.com https://wow.zamimg.com; "
                "frame-ancestors 'none';"
            ),
        )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        return response
LEGACY_DIR = Path(__file__).parent / "static" / "legacy"
TEMPLATES_DIR = Path(__file__).parent / "templates"


async def _run_campaign_checker(database_url: str) -> None:
    """Wrapper that starts the campaign status checker with its own session factory."""
    from guild_portal.services.campaign_service import check_campaign_statuses

    factory = get_session_factory(database_url)
    await check_campaign_statuses(factory)


async def _run_contest_agent(database_url: str) -> None:
    """Wrapper that starts the contest agent with its own session factory."""
    from guild_portal.services.contest_agent import run_contest_agent

    factory = get_session_factory(database_url)
    await run_contest_agent(factory)


async def _auto_book_loop(pool: asyncpg.Pool) -> None:
    """Background loop: checks every 5 minutes for events to auto-book."""
    from guild_portal.services.raid_booking_service import check_and_auto_book, POLL_INTERVAL_SECONDS
    logger.info("Auto-booking scheduler started")
    while True:
        try:
            await check_and_auto_book(pool)
        except Exception as e:
            logger.error("Auto-booking loop error: %s", e, exc_info=True)
        await asyncio.sleep(POLL_INTERVAL_SECONDS)


OPTIONAL_GUILD_SCHEDULER_START_TIMEOUT_SECONDS = 35.0


async def _start_optional_guild_scheduler(
    scheduler,
    *,
    timeout_seconds: float = OPTIONAL_GUILD_SCHEDULER_START_TIMEOUT_SECONDS,
):
    """Start guild sync without making external API availability a web prerequisite."""
    try:
        await asyncio.wait_for(scheduler.start(), timeout=timeout_seconds)
    except Exception as exc:
        logger.warning(
            "Guild sync scheduler unavailable during startup; web application will continue: %s",
            exc,
        )
        try:
            await scheduler.stop()
        except Exception as cleanup_exc:
            logger.warning("Guild sync scheduler cleanup failed: %s", cleanup_exc)
        return None
    return scheduler


def _schedule_optional_guild_scheduler(app, scheduler):
    """Schedule optional integration startup without delaying core readiness."""
    app.state.guild_sync_scheduler = None

    async def initialize():
        initialized = await _start_optional_guild_scheduler(scheduler)
        app.state.guild_sync_scheduler = initialized
        if initialized is not None:
            logger.info("Guild sync scheduler started")
        return initialized

    task = asyncio.create_task(initialize())
    logger.info("Guild sync scheduler initialization scheduled")
    return task


async def _finish_optional_guild_scheduler_start(task, scheduler):
    """Resolve or safely cancel optional startup during application shutdown."""
    if task is None:
        return None
    if not task.done():
        task.cancel()
    try:
        return await task
    except asyncio.CancelledError:
        await scheduler.stop()
    except Exception as exc:
        logger.warning("Guild sync scheduler task cleanup failed: %s", exc)
        await scheduler.stop()
    return None


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("Starting guild platform (env=%s)", settings.app_env)

        # Seed default ranks if needed
        factory = get_session_factory(settings.database_url)
        async with factory() as session:
            try:
                await seed_ranks(session)
            except Exception as exc:
                logger.warning("Seed skipped: %s", exc)

        # Set up asyncpg pool for guild_sync (raw SQL, separate from SQLAlchemy)
        # Converts postgresql+asyncpg:// DSN to plain postgresql:// for asyncpg
        raw_dsn = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
        try:
            guild_sync_pool = await asyncpg.create_pool(raw_dsn, min_size=2, max_size=10)
            app.state.guild_sync_pool = guild_sync_pool
            logger.info("Guild sync asyncpg pool created")
            # Give the bot access to the pool for DM gate checks and onboarding
            from sv_common.discord.bot import set_db_pool
            set_db_pool(guild_sync_pool)
        except Exception as exc:
            logger.warning("Guild sync pool not created (DB may not be available): %s", exc)
            guild_sync_pool = None
            app.state.guild_sync_pool = None

        # Resolve the bot token: prefer encrypted value in discord_config, fall back to env var
        bot_token = settings.discord_bot_token
        if guild_sync_pool is not None:
            try:
                async with guild_sync_pool.acquire() as _bt_conn:
                    _dc_row = await _bt_conn.fetchrow(
                        "SELECT bot_token_encrypted, guild_discord_id FROM common.discord_config LIMIT 1"
                    )
                if _dc_row and _dc_row["bot_token_encrypted"]:
                    from sv_common.crypto import decrypt_secret
                    bot_token = decrypt_secret(_dc_row["bot_token_encrypted"], settings.jwt_secret_key)
                    logger.info("Bot token loaded from database")
            except Exception as exc:
                logger.warning("Could not load bot token from DB, using env var: %s", exc)

        # Start the Discord bot in a background task (skipped if no token)
        bot_task = None
        if bot_token:
            from sv_common.discord.bot import start_bot
            bot_task = asyncio.create_task(start_bot(bot_token))
            logger.info("Discord bot task started")
        else:
            logger.info("No bot token configured — bot not started")

        # Populate app URL in config cache (used by sv_common modules for DM links)
        set_app_url(settings.app_url)

        # Identify this app to the feedback package
        set_program_name("patt-guild-portal")

        # Load site config into the in-process cache
        if guild_sync_pool is not None:
            try:
                async with guild_sync_pool.acquire() as _sc_conn:
                    sc_row = await _sc_conn.fetchrow(
                        "SELECT * FROM common.site_config LIMIT 1"
                    )
                if sc_row:
                    set_site_config(dict(sc_row))
                    logger.info("Site config loaded: guild=%s", sc_row["guild_name"])
                else:
                    logger.warning("No site_config row found — using defaults")
            except Exception as exc:
                logger.warning("Failed to load site_config (table may not exist yet): %s", exc)

        # Pre-warm gear plan slot metadata cache from ref.gear_plan_slots
        if guild_sync_pool is not None:
            try:
                from guild_portal.services.gear_plan_service import load_slot_meta
                await load_slot_meta(guild_sync_pool)
                logger.info("Gear plan slot metadata loaded")
            except Exception as exc:
                logger.warning("Failed to load gear plan slot metadata: %s", exc)

        # Inject site config accessor into Jinja2 template globals
        from guild_portal.templating import templates as _tmpl
        _tmpl.env.globals["site"] = get_site_config

        # Register Jinja2 filters
        from sv_common.guild_sync.ah_service import copper_to_gold_str
        _tmpl.env.filters["gold"] = copper_to_gold_str

        def _format_gold(value):
            """Format an integer gold amount as '10,000g'."""
            if value is None:
                return "—"
            try:
                return f"{int(value):,}g"
            except (ValueError, TypeError):
                return str(value)
        _tmpl.env.filters["format_gold"] = _format_gold

        # Start auto-booking scheduler (requires guild_sync_pool)
        auto_book_task = None
        if guild_sync_pool:
            auto_book_task = asyncio.create_task(_auto_book_loop(guild_sync_pool))

        # Start campaign status checker background task
        campaign_checker_task = asyncio.create_task(
            _run_campaign_checker(settings.database_url)
        )
        logger.info("Campaign status checker task started")

        # Start contest agent background task
        contest_agent_task = asyncio.create_task(
            _run_contest_agent(settings.database_url)
        )
        logger.info("Contest agent task started")

        # Start guild sync scheduler (skipped if Blizzard creds or Discord bot missing)
        guild_scheduler = None
        guild_scheduler_start_task = None
        scheduler_candidate = None
        audit_channel_id_str = None
        audit_channel_id_int = None
        if guild_sync_pool:
            async with guild_sync_pool.acquire() as _conn:
                audit_channel_id_str = await _conn.fetchval(
                    "SELECT audit_channel_id FROM common.discord_config LIMIT 1"
                )
            if audit_channel_id_str:
                try:
                    audit_channel_id_int = int(audit_channel_id_str)
                except (ValueError, TypeError):
                    logger.warning("Invalid audit_channel_id in DB (%r) — scheduler will not start", audit_channel_id_str)
        if (
            guild_sync_pool
            and settings.blizzard_client_id
            and settings.blizzard_client_secret
            and bot_token
            and audit_channel_id_int
        ):
            from sv_common.guild_sync.scheduler import GuildSyncScheduler
            from sv_common.discord.bot import get_bot
            discord_bot = get_bot()
            scheduler_candidate = GuildSyncScheduler(
                db_pool=guild_sync_pool,
                discord_bot=discord_bot,
                audit_channel_id=audit_channel_id_int,
            )
            guild_scheduler_start_task = _schedule_optional_guild_scheduler(
                app,
                scheduler_candidate,
            )
        else:
            app.state.guild_sync_scheduler = None
            logger.info("Guild sync scheduler skipped (missing credentials or audit channel not configured)")

        yield

        # Graceful shutdown
        if auto_book_task is not None:
            auto_book_task.cancel()
            try:
                await auto_book_task
            except asyncio.CancelledError:
                pass

        campaign_checker_task.cancel()
        try:
            await campaign_checker_task
        except asyncio.CancelledError:
            pass

        contest_agent_task.cancel()
        try:
            await contest_agent_task
        except asyncio.CancelledError:
            pass

        if scheduler_candidate is not None:
            guild_scheduler = await _finish_optional_guild_scheduler_start(
                guild_scheduler_start_task,
                scheduler_candidate,
            )

        if guild_scheduler is not None:
            await guild_scheduler.stop()

        if guild_sync_pool is not None:
            await guild_sync_pool.close()

        if bot_task is not None:
            from sv_common.discord.bot import stop_bot
            await stop_bot()
            bot_task.cancel()

        engine = get_engine(settings.database_url)
        await engine.dispose()
        logger.info("Guild platform shutdown complete")

    from guild_portal.version import APP_VERSION

    app = FastAPI(
        title="Pull All The Things Guild Platform",
        version=APP_VERSION,
        lifespan=lifespan,
    )

    # Security headers on every response
    app.add_middleware(SecurityHeadersMiddleware)

    # Same-origin protection for unsafe requests carrying the session cookie
    from guild_portal.middleware.csrf import CookieSameOriginMiddleware
    app.add_middleware(CookieSameOriginMiddleware)

    # Activity tracking — records page views per authenticated user (post-response, no latency)
    from guild_portal.middleware.activity import ActivityMiddleware
    app.add_middleware(ActivityMiddleware)

    # ---------------------------------------------------------------------------
    # Exception handlers
    # ---------------------------------------------------------------------------

    from guild_portal.templating import templates as _templates

    @app.exception_handler(404)
    async def not_found_handler(request: Request, exc):
        # Only render HTML for browser requests; return JSON for API paths
        if request.url.path.startswith("/api/"):
            return Response(
                content='{"ok":false,"error":"Not found"}',
                status_code=404,
                media_type="application/json",
            )
        return _templates.TemplateResponse(
            "public/404.html",
            {"request": request, "current_member": None, "active_campaigns": []},
            status_code=404,
        )

    @app.exception_handler(500)
    async def server_error_handler(request: Request, exc):
        error_id = str(uuid.uuid4())[:8]
        logger.error("Server error %s on %s: %s", error_id, request.url.path, exc)
        if request.url.path.startswith("/api/"):
            return Response(
                content=f'{{"ok":false,"error":"Internal server error","error_id":"{error_id}"}}',
                status_code=500,
                media_type="application/json",
            )
        return _templates.TemplateResponse(
            "public/500.html",
            {
                "request": request,
                "current_member": None,
                "active_campaigns": [],
                "error_id": error_id,
            },
            status_code=500,
        )

    # Rate limiting for login endpoint
    @app.middleware("http")
    async def rate_limit_login(request: Request, call_next: Callable) -> Response:
        if request.url.path == "/api/v1/auth/login" and request.method == "POST":
            client_ip = request.client.host if request.client else "unknown"
            if not _check_rate_limit(client_ip):
                logger.warning("Rate limit hit for IP %s on login", client_ip)
                return Response(
                    content='{"ok":false,"error":"Too many login attempts. Try again in a minute."}',
                    status_code=429,
                    media_type="application/json",
                )
        return await call_next(request)

    # Setup guard middleware — redirects to /setup if first-run not complete
    @app.middleware("http")
    async def setup_guard(request: Request, call_next: Callable) -> Response:
        path = request.url.path
        if not get_site_config().get("setup_complete"):
            exempt = (
                path.startswith("/setup")
                or path.startswith("/static")
                or path == "/favicon.ico"
                or path.startswith("/api/v1/setup")
                or path.startswith("/api/health")
            )
            if not exempt:
                return RedirectResponse("/setup")
        return await call_next(request)

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

        @app.get("/favicon.ico", include_in_schema=False)
        async def favicon():
            return FileResponse(
                STATIC_DIR / "img" / "favicon.svg",
                media_type="image/svg+xml",
            )

    # Serve legacy HTML files at their original URL paths (Phase 5)
    # These were previously at repo root served by Nginx; now served by FastAPI.
    if LEGACY_DIR.exists():
        _legacy_files = {
            "raid-admin": "raid-admin.html",
            "mitos-corner": "mitos-corner.html",
        }

        def _make_legacy_handler(filename: str):
            filepath = LEGACY_DIR / filename

            async def _handler():
                return FileResponse(filepath, media_type="text/html")

            return _handler

        for _route, _file in _legacy_files.items():
            app.add_api_route(
                f"/{_route}",
                _make_legacy_handler(_file),
                methods=["GET"],
                include_in_schema=False,
            )
            # Also serve with .html extension for backwards compat
            app.add_api_route(
                f"/{_file}",
                _make_legacy_handler(_file),
                methods=["GET"],
                include_in_schema=False,
            )

        # Redirects for legacy roster pages → new dynamic /roster route
        @app.get("/roster.html", include_in_schema=False)
        async def roster_html_redirect():
            return RedirectResponse(url="/roster", status_code=301)

        @app.get("/roster-view.html", include_in_schema=False)
        async def roster_view_html_redirect():
            return RedirectResponse(url="/roster", status_code=301)

        # Serve patt-config.json
        _config_path = LEGACY_DIR / "patt-config.json"

        async def _serve_patt_config():
            return FileResponse(_config_path, media_type="application/json")

        app.add_api_route(
            "/patt-config.json",
            _serve_patt_config,
            methods=["GET"],
            include_in_schema=False,
        )

    # Register API routes
    from guild_portal.api.health import router as health_router
    from guild_portal.api.admin_routes import router as admin_router
    from guild_portal.api.guild_routes import router as guild_router
    from guild_portal.api.auth_routes import router as auth_router
    from guild_portal.api.bnet_auth_routes import router as bnet_auth_router
    from guild_portal.api.member_routes import router as member_router
    from guild_portal.api.feedback_routes import router as feedback_router
    from guild_portal.api.campaign_routes import (
        admin_campaign_router,
        vote_router,
        public_campaign_router,
    )
    from sv_common.guild_sync.api.routes import guild_sync_router, identity_router
    from sv_common.guild_sync.api.crafting_routes import crafting_router
    from guild_portal.api.recruiting_routes import router as recruiting_router
    from guild_portal.api.bis_routes import router as bis_router
    from guild_portal.api.gear_plan_routes import router as gear_plan_router
    from guild_portal.api.gear_plan_routes import items_router as items_router
    from guild_portal.api.gear_needs_routes import router as gear_needs_router
    from guild_portal.api.spec_wheel_routes import router as spec_wheel_router

    from guild_portal.api.forever_upload import router as forever_upload_router

    app.include_router(forever_upload_router)
    app.include_router(health_router, prefix="/api")
    app.include_router(auth_router)
    app.include_router(bnet_auth_router)
    app.include_router(member_router)
    app.include_router(feedback_router)
    app.include_router(admin_router)
    app.include_router(admin_campaign_router)
    app.include_router(recruiting_router)
    app.include_router(guild_router)
    app.include_router(vote_router)
    app.include_router(public_campaign_router)
    app.include_router(guild_sync_router)
    app.include_router(identity_router)
    app.include_router(crafting_router)
    app.include_router(bis_router)
    app.include_router(gear_needs_router)
    app.include_router(gear_plan_router)
    app.include_router(items_router)
    app.include_router(spec_wheel_router)

    # Register page routes (server-rendered HTML)
    from guild_portal.pages.auth_pages import router as auth_page_router
    from guild_portal.pages.vote_pages import router as vote_page_router
    from guild_portal.pages.admin_pages import router as admin_page_router
    from guild_portal.pages.public_pages import router as public_page_router
    from guild_portal.pages.profile_pages import router as profile_page_router
    from guild_portal.pages.gear_plan_pages import router as gear_plan_page_router
    from guild_portal.pages.spec_wheel_pages import router as spec_wheel_page_router

    app.include_router(public_page_router)
    app.include_router(auth_page_router)
    app.include_router(vote_page_router)
    app.include_router(admin_page_router)
    app.include_router(profile_page_router)
    app.include_router(gear_plan_page_router)
    app.include_router(spec_wheel_page_router)

    # Setup wizard routes (API + pages)
    from guild_portal.api.setup_routes import router as setup_api_router
    from guild_portal.pages.setup_pages import router as setup_page_router
    app.include_router(setup_api_router)
    app.include_router(setup_page_router)

    return app


# Module-level app instance for uvicorn direct import (non-factory mode)
# Use create_app() factory for tests and development server.
