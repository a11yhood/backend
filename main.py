"""Main application entry point for a11yhood API.

Sets up FastAPI app with CORS middleware and routes for the accessible product community.
All endpoints are organized by domain in routers/ and use database_adapter for dual DB support.
"""
import os
import uuid

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from config import load_settings_from_env, settings
from routers import (
    activities,
    blog_posts,
    collections,
    dev,
    discussions,
    images,
    product_urls,
    products,
    ratings,
    requests,
    scrapers,
    sources,
    tag_suggestions,
    users,
)
from services.auth import ensure_moderator_or_admin, get_current_user
from services.database import get_db
from services.scheduled_scrapers import get_scheduled_scraper_service

# Set at deploy time (see .github/workflows/vercel-deploy.yml): the release tag without its "v".
APP_VERSION = os.getenv("APP_VERSION") or "dev"

app = FastAPI(
    title="a11yhood API",
    version=APP_VERSION,
    description=(
        "API for a11yhood - Accessible Product Community\n\n"
        "Timestamp contract:\n"
        "- All API timestamps are UTC ISO 8601 strings with a time component.\n"
        "- Example: `2026-04-16T00:00:00+00:00`\n"
        "- Date-only strings such as `2026-04-16` are not part of the public API contract."
    )
)

import logging
import re
from functools import lru_cache

# Configure structured logging for the entire application
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

# Setup rate limiter
limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

logger = logging.getLogger(__name__)


def _should_run_scheduler() -> bool:
    """Return whether background scheduler should run in this process.

    Vercel serverless functions are ephemeral and not suitable for persistent
    background jobs. Allow explicit override via ENABLE_SCHEDULER=true.
    """
    if os.getenv("ENABLE_SCHEDULER", "").lower() in {"1", "true", "yes"}:
        return True
    return os.getenv("VERCEL") != "1"


def _is_production(app_settings) -> bool:
    """Single source of truth for whether the app is running in production.

    Checks the ENVIRONMENT/ENV process env vars first, then falls back to the
    loaded settings' ENVIRONMENT field (covers values set only via .env file,
    which pydantic-settings does not mirror into os.environ).
    """
    if os.getenv("ENVIRONMENT", "").strip().lower() == "production":
        return True
    if os.getenv("ENV", "").strip().lower() == "production":
        return True
    return (app_settings.ENVIRONMENT or "").strip().lower() == "production"


@app.on_event("startup")
async def validate_security_configuration():
    """Validate critical security settings on startup.

    Prevents common misconfigurations that could compromise security.
    Raises RuntimeError for critical issues that must be fixed before running.
    """
    # Reload settings within the function so tests that patch environment
    # (e.g., startup security tests) observe the updated values without
    # weakening production behavior.
    # Use a fresh settings instance so env patches in tests are respected.
    local_settings = load_settings_from_env()

    # Log CORS configuration status
    cors_origins = get_cors_origins()
    logger.info(f"CORS origins configured: {cors_origins}")


    # Detect production environment from explicit environment flags.
    is_production = _is_production(local_settings)

    # CRITICAL: Prevent TEST_MODE in production
    if local_settings.TEST_MODE and is_production:
        raise RuntimeError(
            "🚨 CRITICAL SECURITY ERROR: TEST_MODE=true in production environment!\n"
            "\n"
            "This bypasses authentication and allows anyone to impersonate users.\n"
            "\n"
            "Action required:\n"
            "  1. Set TEST_MODE=false in your .env file\n"
            "  2. Restart the application\n"
            "\n"
            "Production detected due to:\n"
            f"  - SUPABASE_URL: {local_settings.SUPABASE_URL}\n"
            f"  - CORS_ORIGINS: {cors_origins}\n"
        )

    # CRITICAL: Validate SECRET_KEY in production
    if is_production:
        if local_settings.SECRET_KEY == "dev-secret-key-change-in-production":
            raise RuntimeError(
                "🚨 CRITICAL SECURITY ERROR: Default SECRET_KEY in production!\n"
                "\n"
                "Using the default key compromises JWT token security.\n"
                "\n"
                "Action required:\n"
                "  1. Generate a secure key:\n"
                "     python -c 'import secrets; print(secrets.token_hex(32))'\n"
                "  2. Set SECRET_KEY in your .env file\n"
                "  3. Restart the application\n"
            )

        if len(local_settings.SECRET_KEY) < 32:
            raise RuntimeError(
            f"🚨 CRITICAL SECURITY ERROR: SECRET_KEY too short ({len(local_settings.SECRET_KEY)} chars)!\n"
                "\n"
                "Production requires a SECRET_KEY of at least 32 characters.\n"
                "\n"
                "Action required:\n"
                "  1. Generate a secure key:\n"
                "     python -c 'import secrets; print(secrets.token_hex(32))'\n"
                "  2. Set SECRET_KEY in your .env file\n"
                "  3. Restart the application\n"
            )

    # Warnings for development mode
    if local_settings.TEST_MODE:
        logger.warning(
            "⚠️  TEST_MODE enabled - Development authentication active\n"
            "   - Dev tokens (dev-token-*) will be accepted\n"
            "   - Mock user accounts will be available\n"
            "   - NEVER enable TEST_MODE in production!\n"
        )

    if local_settings.TEST_MODE and local_settings.ALLOW_TEST_DATA_MUTATION:
        from services.dev_mode import assert_test_environment_on_startup
        assert_test_environment_on_startup(local_settings)

    if local_settings.SECRET_KEY == "dev-secret-key-change-in-production" and not is_production:
        logger.warning(
            "⚠️  Using default SECRET_KEY in development\n"
            "   This is OK for local testing but generate a unique key for staging/production.\n"
        )

    # Log security configuration status
    logger.info(
        f"Security configuration validated:\n"
        f"  - Production mode: {is_production}\n"
        f"  - TEST_MODE: {local_settings.TEST_MODE}\n"
        f"  - SECRET_KEY length: {len(local_settings.SECRET_KEY)} chars\n"
        f"  - CORS origins: {len(get_cors_origins())} configured\n"
    )

    # Initialize scheduled scrapers only in long-running process environments.
    if not local_settings.TEST_MODE and _should_run_scheduler():
        try:
            scheduler_service = get_scheduled_scraper_service()
            db = get_db()
            scheduler_service.initialize(db)
            scheduler_service.start()
            logger.info("Scheduled scraper service started")
        except Exception as e:
            logger.error(f"Failed to initialize scheduled scrapers: {e}")
            # Don't fail startup if scheduler fails, just log the error
    else:
        logger.info("Scheduled scrapers disabled for this environment")


@app.on_event("shutdown")
async def shutdown_scheduled_scrapers():
    """Stop scheduled scrapers on shutdown"""
    if not _should_run_scheduler():
        return

    try:
        scheduler_service = get_scheduled_scraper_service()
        scheduler_service.stop()
        logger.info("Scheduled scraper service stopped")
    except Exception as e:
        logger.error(f"Error stopping scheduled scrapers: {e}")

def get_cors_origins():
    """Build strict CORS allowlist from environment.

    Security: Never use wildcard origins with credentials.
    Dev uses Vite proxy, so only HTTPS localhost needs direct CORS access.
    Production must explicitly set CORS_ORIGINS.
    """
    # Use only CORS_ORIGINS (comma-separated)
    origins = set()
    if settings.CORS_ORIGINS:
        origins.update(_normalize_origin(o) for o in settings.CORS_ORIGINS.split(",") if o.strip())
    return list(origins)


def _normalize_origin(value: str) -> str:
    """Normalize origin values for reliable matching.

    Example: https://a11yhood.org/ -> https://a11yhood.org
    """
    return value.strip().rstrip("/")


@lru_cache(maxsize=128)
def _validated_cors_origin_regex(pattern: str) -> str | None:
    """Validate a CORS origin regex once per unique pattern value."""
    normalized_pattern = (pattern or "").strip()
    if not normalized_pattern:
        return None
    try:
        re.compile(normalized_pattern)
    except re.error:
        logger.error("Ignoring invalid CORS_ORIGIN_REGEX: %r", normalized_pattern)
        return None
    return normalized_pattern


def get_cors_origin_regex() -> str | None:
    """Return the optional CORS_ORIGIN_REGEX, or None when unset or invalid.

    Starlette matches it with ``re.fullmatch``. An invalid pattern is ignored
    (and logged) so a typo cannot widen access or stop the app from starting.
    """
    return _validated_cors_origin_regex((settings.CORS_ORIGIN_REGEX or "").strip())


def _request_origin_if_allowed(request: Request) -> str | None:
    """Return request Origin when it is allowlisted or matches CORS_ORIGIN_REGEX."""
    raw_origin = request.headers.get("origin")
    if not raw_origin:
        return None

    normalized_origin = _normalize_origin(raw_origin)
    allowed_origins = set(get_cors_origins())
    if normalized_origin in allowed_origins:
        return normalized_origin
    origin_regex = get_cors_origin_regex()
    if origin_regex and re.fullmatch(origin_regex, normalized_origin):
        return normalized_origin
    return None

# ============================================================================
# Security Middleware
# ============================================================================

# CORS middleware - must be added before app startup
# Guard against multiple additions (e.g., in tests that reload modules)
if not any(isinstance(m, type) and issubclass(m, type) and
           getattr(m, '__name__', None) == 'CORSMiddleware'
           for m in [type(middleware) for middleware in getattr(app, 'user_middleware', [])]):
    cors_origins = get_cors_origins()
    logger.info(f"CORS origins at startup: {cors_origins}")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=get_cors_origin_regex(),
        allow_credentials=True,
        allow_methods=["POST", "OPTIONS", "GET", "PUT", "DELETE", "PATCH"],
        allow_headers=[
            "authorization",
            "content-type",
            "x-forwarded-authorization",
            "accept",
            "origin",
            "x-requested-with",
        ],
        max_age=86400,
    )

# Security headers middleware
@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    """Add security headers to all responses."""
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    request.state.request_id = request_id

    response = await call_next(request)

    # Ensure allowed origins always receive CORS headers, including error responses.
    # This complements CORSMiddleware and prevents opaque browser failures on 401/403/500.
    allowed_origin = _request_origin_if_allowed(request)
    if allowed_origin:
        response.headers.setdefault("Access-Control-Allow-Origin", allowed_origin)
        response.headers.setdefault("Access-Control-Allow-Credentials", "true")
        vary_value = response.headers.get("Vary", "")
        if "Origin" not in vary_value:
            response.headers["Vary"] = "Origin" if not vary_value else f"{vary_value}, Origin"
        if request.method == "OPTIONS":
            response.headers.setdefault(
                "Access-Control-Allow-Methods",
                "GET, POST, PUT, PATCH, DELETE, OPTIONS",
            )
            response.headers.setdefault(
                "Access-Control-Allow-Headers",
                "authorization, content-type, x-forwarded-authorization",
            )
            response.headers.setdefault("Access-Control-Max-Age", "86400")

    response.headers["X-Request-ID"] = request_id

    # Prevent MIME type sniffing
    response.headers["X-Content-Type-Options"] = "nosniff"

    # Prevent clickjacking
    response.headers["X-Frame-Options"] = "DENY"

    # Enable XSS protection
    response.headers["X-XSS-Protection"] = "1; mode=block"

    # Content Security Policy. A route may set a stricter policy of its own.
    route_csp = response.headers.get("Content-Security-Policy")
    # In dev mode, relax CSP to allow Swagger/ReDoc UI and other dev tools
    if settings.TEST_MODE:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
            "img-src 'self' data: https:; "
            "font-src 'self' https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
            "connect-src 'self'; "
            "frame-ancestors 'none'"
        )
    else:
        # Production: Allow CDN for Swagger/ReDoc UI documentation
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https:; "
            "font-src 'self' https://cdn.jsdelivr.net; "
            "connect-src 'self' https://cdn.jsdelivr.net; "
            "frame-ancestors 'none'"
        )

    if route_csp:
        response.headers["Content-Security-Policy"] = route_csp

    # HSTS (only in production with HTTPS)
    if not settings.TEST_MODE:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )

    # Referrer policy
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"

    # Permissions policy
    response.headers["Permissions-Policy"] = (
        "geolocation=(), microphone=(), camera=()"
    )

    return response


@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(request: Request, exc: RequestValidationError):
    """Log and return structured request validation failures (HTTP 422)."""
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    errors = exc.errors()

    first_error = errors[0] if errors else {}
    first_loc = ".".join(str(part) for part in first_error.get("loc", []))
    first_msg = first_error.get("msg", "Validation error")
    detail_message = (
        f"{first_loc}: {first_msg}" if first_loc else str(first_msg or "Validation error")
    )

    # For multipart uploads, capture actual form field names to diagnose field-name mismatches.
    form_field_names: list[str] | None = None
    content_type_header = request.headers.get("content-type", "")
    if "multipart/form-data" in content_type_header or "application/x-www-form-urlencoded" in content_type_header:
        try:
            form = await request.form()
            form_field_names = list(form.keys())
        except Exception:
            form_field_names = ["<error reading form>"]

    logger.warning(
        "Request validation failed: %s %s request_id=%s content_type=%s content_length=%s"
        " form_fields=%s errors=%s",
        request.method,
        request.url.path,
        request_id,
        request.headers.get("content-type"),
        request.headers.get("content-length"),
        form_field_names,
        errors,
    )

    response = JSONResponse(
        status_code=422,
        content={
            "detail": detail_message,
            "message": detail_message,
            "errors": errors,
            "request_id": request_id,
        },
    )
    response.headers["X-Request-ID"] = request_id
    return response

# Trusted hosts (prevent host header injection)
allowed_hosts = ["localhost", "127.0.0.1", "0.0.0.0", "testserver"]
# Keep TestClient stable even when shell env vars temporarily override TEST_MODE.


def _extract_host(raw_value: str) -> str:
    """Normalize configured host values for TrustedHostMiddleware."""
    value = raw_value.strip()
    if not value:
        return ""
    return value.replace("https://", "").replace("http://", "").split("/")[0]

# Add hosts derived from CORS origins.
if settings.CORS_ORIGINS:
    for raw_origin in settings.CORS_ORIGINS.split(","):
        host = _extract_host(raw_origin)
        if host and host not in allowed_hosts:
            allowed_hosts.append(host)

# Optional explicit allowlist from environment/config.
# Example: ALLOWED_HOSTS=api.example.com,staging.example.com,*.vercel.app
if settings.ALLOWED_HOSTS:
    for raw_host in settings.ALLOWED_HOSTS.split(","):
        host = _extract_host(raw_host)
        if host and host not in allowed_hosts:
            allowed_hosts.append(host)

app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=allowed_hosts
)

# Global exception handler
from services.error_handler import handle_exception

app.add_exception_handler(Exception, handle_exception)

# ============================================================================
# Root Endpoints
# ============================================================================

@app.get("/")
@limiter.limit("60/minute")  # Prevent abuse
async def root(request: Request):
    """API root endpoint."""
    return {
        "message": "a11yhood API",
        "version": APP_VERSION,
        "status": "running"
    }


@app.get("/health")
async def health_check(db=Depends(get_db)):
    """Health check endpoint (no rate limit for monitoring)."""
    # Load fresh settings to report current mode
    current_settings = load_settings_from_env()

    # Detect production environment
    is_production = _is_production(current_settings)

    if not current_settings.SUPABASE_URL or "dummy" in current_settings.SUPABASE_URL:
        database_status = "unconfigured"
    else:
        try:
            db.table("supported_sources").select("id").limit(1).execute()
            database_status = "connected"
        except Exception as exc:
            logger.warning(f"Health check database probe failed: {exc}")
            database_status = "error"

    response = {
        "status": "healthy",
        "version": APP_VERSION,
        "mode": "production" if is_production else "development",
        "test_mode": current_settings.TEST_MODE,
        "database": database_status,
    }

    # Optional build metadata so a deployment can be verified against a commit.
    git_sha = os.getenv("GIT_SHA") or os.getenv("COMMIT_SHA") or os.getenv("VERCEL_GIT_COMMIT_SHA")
    if git_sha:
        response["git_sha"] = git_sha

    return response


@app.get("/api/scraping-logs")
async def get_scraping_logs(
    limit: int = Query(50, le=100),
    offset: int = Query(0, ge=0),
    source: str | None = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Backward-compatible scraping logs endpoint used by frontend.

    Mirrors /api/scrapers/logs semantics so older frontend paths still return real data.
    Admins and moderators only.
    """
    ensure_moderator_or_admin(current_user)
    query = db.table("scraping_logs").select("*")

    if source:
        query = query.eq("source", source)

    response = query.range(offset, offset + limit - 1).order("created_at", desc=True).execute()
    return response.data


@app.get("/api/scrapers/schedule")
async def get_scheduled_scrapers(current_user: dict = Depends(get_current_user)):
    """Get status of scheduled scrapers (admins and moderators)"""
    ensure_moderator_or_admin(current_user)
    try:
        scheduler_service = get_scheduled_scraper_service()
        jobs = await scheduler_service.get_jobs()
        return {
            "status": "enabled" if scheduler_service.scheduler and scheduler_service.scheduler.running else "disabled",
            "jobs": jobs
        }
    except Exception as e:
        logger.error(f"Error getting scheduled scrapers status: {e}")
        return {
            "status": "error",
            "error": "Scheduler status is unavailable",
            "jobs": []
        }


# Include routers
app.include_router(tag_suggestions.router)
app.include_router(products.router)
app.include_router(ratings.router)
app.include_router(discussions.router)
app.include_router(activities.router)
app.include_router(scrapers.router)
app.include_router(requests.router)
app.include_router(users.router)
app.include_router(product_urls.router)
app.include_router(images.router)
app.include_router(collections.router)
app.include_router(blog_posts.router)
app.include_router(sources.router)
if settings.TEST_MODE:
    app.include_router(dev.router)
    app.include_router(dev.test_router)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
