import hmac
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel

from models.scrapers import (
    OAuthConfigCreate,
    OAuthConfigResponse,
    OAuthConfigUpdate,
    ScraperTriggerRequest,
    ScrapingLogResponse,
)
from routers.products import get_product_tag_rows, get_tags_map, set_product_tags
from scrapers import ScraperUtilities
from scrapers.core.contracts import ScrapeMode, ScrapeRunContext
from scrapers.core.github_adapter import GitHubSourceAdapter
from scrapers.core.ravelry_adapter import RavelrySourceAdapter
from scrapers.core.thingiverse_adapter import ThingiverseSourceAdapter
from scrapers.github import GitHubScraper
from scrapers.ravelry import RavelryScraper
from scrapers.thingiverse import ThingiverseScraper
from services.auth import ensure_moderator_or_admin, get_current_user
from services.database import get_db
from services.http_errors import server_error
from services.id_generator import normalize_to_snake_case
from services.image_references import get_or_create_image_id, resolve_image_value
from services.limiter import limiter
from services.scraper_registry import SCRAPERS, is_scraper, requires_oauth, uses_oauth
from services.scrapers import ScraperOAuth, ScraperService
from services.sources import extract_domain, find_source_for_domain
from supabase import Client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/scrapers", tags=["scrapers"])


class AvailableScraper(BaseModel):
    name: str
    label: str
    requires_oauth: bool
    oauth_optional: bool
    has_search_terms: bool
    is_authorized: bool | None = None


class LoadUrlRequest(BaseModel):
    """Request model for load-url endpoint"""

    url: str


async def _dispatch_scrape(
    scraper_service: ScraperService, source: str, access_token: str | None = None, **options
) -> dict | None:
    """Run the `scrape_<source>` method for a registered scraper; None if there isn't one."""
    method = getattr(scraper_service, f"scrape_{source}", None) if is_scraper(source) else None
    if method is None:
        return None
    if requires_oauth(source):
        options["access_token"] = access_token
    return await method(**options)


async def _run_scraper_and_log(
    scraper_service: ScraperService,
    source: str,
    user_id: str,
    database: Client,
    access_token: str | None = None,
    test_mode: bool = False,
    test_limit: int = 5,
):
    """Run a scraper and save the log to the database"""
    try:
        result = await _dispatch_scrape(
            scraper_service,
            source,
            access_token=access_token,
            test_mode=test_mode,
            test_limit=test_limit,
        )
        if result is None:
            result = {
                "source": source,
                "status": "error",
                "error_message": f"Unknown source: {source}",
                "products_found": 0,
                "products_added": 0,
                "products_updated": 0,
                "duration_seconds": 0,
            }

        logger.info(
            "Scraper run finished source=%s status=%s harness=%s found=%s added=%s updated=%s",
            source,
            result.get("status"),
            result.get("harness", "unknown"),
            result.get("products_found", 0),
            result.get("products_added", 0),
            result.get("products_updated", 0),
        )

        ScraperUtilities.set_last_scrape_time(database, result["source"], result, user_id=user_id)

    except Exception as e:
        error_result = {
            "source": source,
            "products_found": 0,
            "products_added": 0,
            "products_updated": 0,
            "duration_seconds": 0,
            "status": "error",
            "error_message": str(e),
        }
        ScraperUtilities.set_last_scrape_time(database, source, error_result, user_id=user_id)


def _require_cron_secret(authorization: str | None) -> None:
    """Authorize scheduler endpoints using CRON_SECRET bearer token."""
    secret = (os.getenv("CRON_SECRET") or "").strip()
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="CRON_SECRET is not configured for scheduled scraper endpoints",
        )

    expected = f"Bearer {secret}"
    if not hmac.compare_digest((authorization or "").encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Invalid cron authorization")


async def _run_scraper_now(db, source: str) -> dict:
    """Run one source synchronously for scheduler contexts.

    Always records a scraping_logs row, including on failure: this is the
    Vercel Cron entry point, and a bare raise here previously meant a failed
    cron run (missing OAuth token, network error, etc.) left no trace in
    scraping_logs at all, since set_last_scrape_time was only ever reached on
    the success path below.
    """
    scraper_service = ScraperService(db)

    try:
        access_token = None
        if uses_oauth(source):
            config_response = (
                db.table("oauth_configs").select("access_token").eq("platform", source).execute()
            )

            if requires_oauth(source):
                if not config_response.data:
                    raise HTTPException(
                        status_code=400,
                        detail=f"OAuth not configured for {source}. Please authorize in admin settings.",
                    )

                access_token = config_response.data[0].get("access_token")
                if not access_token:
                    raise HTTPException(
                        status_code=400,
                        detail=f"No access token found for {source}. Please authorize in admin settings.",
                    )
            else:
                if config_response.data:
                    access_token = config_response.data[0].get("access_token") or None

        result = await _dispatch_scrape(scraper_service, source, access_token=access_token)
        if result is None:
            raise HTTPException(status_code=400, detail=f"Unknown source: {source}")

        logger.info(
            "Scheduled sync scraper run source=%s status=%s harness=%s found=%s added=%s updated=%s",
            source,
            result.get("status"),
            result.get("harness", "unknown"),
            result.get("products_found", 0),
            result.get("products_added", 0),
            result.get("products_updated", 0),
        )
        ScraperUtilities.set_last_scrape_time(db, result["source"], result, user_id="scheduled")
        return result
    except Exception as e:
        error_message = e.detail if isinstance(e, HTTPException) else str(e)
        logger.error("Scheduled sync scraper run source=%s failed: %s", source, error_message)
        ScraperUtilities.set_last_scrape_time(
            db,
            source,
            {
                "source": source,
                "products_found": 0,
                "products_added": 0,
                "products_updated": 0,
                "duration_seconds": 0,
                "status": "error",
                "error_message": str(error_message),
            },
            user_id="scheduled",
        )
        raise


@router.post("/trigger", response_model=dict)
async def trigger_scraper(
    request: ScraperTriggerRequest,
    background_tasks: BackgroundTasks,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """
    Trigger a scraping job (admin only)
    Runs in background to avoid blocking
    """
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    scraper_service = ScraperService(db)

    # Get OAuth token from database
    access_token = None
    if uses_oauth(request.source.value):
        config_response = (
            db.table("oauth_configs")
            .select("access_token")
            .eq("platform", request.source.value)
            .execute()
        )

        if requires_oauth(request.source.value):
            if not config_response.data:
                raise HTTPException(
                    status_code=400,
                    detail=f"OAuth not configured for {request.source.value}. Please authorize in admin settings.",
                )

            access_token = config_response.data[0].get("access_token")
            if not access_token:
                raise HTTPException(
                    status_code=400,
                    detail=f"No access token found for {request.source.value}. Please authorize in admin settings.",
                )
        else:
            # GitHub token is optional (scraper can run unauthenticated but is rate limited)
            if config_response.data:
                access_token = config_response.data[0].get("access_token") or None

    # Start scraping in background
    background_tasks.add_task(
        _run_scraper_and_log,
        scraper_service=scraper_service,
        source=request.source.value,
        user_id=current_user["id"],
        database=db,
        access_token=access_token,
        test_mode=request.test_mode,
        test_limit=request.test_limit,
    )

    return {
        "message": f"Scraping started for {request.source.value}",
        "test_mode": request.test_mode,
        "test_limit": request.test_limit if request.test_mode else None,
    }


@router.get("/cron/{source}", response_model=dict)
async def run_scraper_from_cron(
    source: str,
    authorization: str | None = Header(default=None),
    db=Depends(get_db),
):
    """Run one scraper source for Vercel Cron using CRON_SECRET bearer auth."""
    _require_cron_secret(authorization)

    if not is_scraper(source):
        supported = ", ".join(info.name for info in SCRAPERS)
        raise HTTPException(status_code=400, detail=f"Supported cron sources: {supported}")

    result = await _run_scraper_now(db, source)
    return {
        "success": True,
        "source": source,
        "result": result,
    }


_GITHUB_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")


def parse_minimal_candidate(raw_url: str) -> tuple[str, str, dict] | None:
    """Recognize a GitHub, Ravelry or Thingiverse product URL.

    The host must be the site itself, so a supported URL placed in another
    site's query string or path doesn't match.
    """
    try:
        parsed = urlparse(raw_url.strip())
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or parsed.username or parsed.password:
        return None
    if port not in (None, 80, 443):
        return None

    host = (parsed.hostname or "").lower()
    segments = [segment for segment in parsed.path.split("/") if segment]

    if host in {"github.com", "www.github.com"} and len(segments) >= 2:
        owner = segments[0]
        repo = segments[1].removesuffix(".git")
        if _GITHUB_NAME.match(owner) and _GITHUB_NAME.match(repo):
            canonical = f"https://github.com/{owner}/{repo}"
            return "github", canonical, {"source_url": canonical}

    if host in {"ravelry.com", "www.ravelry.com"} and segments[:2] == ["patterns", "library"]:
        if len(segments) >= 3:
            permalink = segments[2]
            canonical = f"https://www.ravelry.com/patterns/library/{permalink}"
            return "ravelry", canonical, {"id": permalink, "source_url": canonical}

    if host in {"thingiverse.com", "www.thingiverse.com"} and segments:
        thing = re.fullmatch(r"thing:(\d+)", segments[0])
        if thing:
            canonical = f"https://www.thingiverse.com/thing:{thing.group(1)}"
            return "thingiverse", canonical, {"id": thing.group(1), "source_url": canonical}

    return None


@router.post("/load-url")
@limiter.limit("20/minute")
async def load_url(
    request: Request,
    payload: LoadUrlRequest,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> dict:
    """
    Check if a product with this URL exists in the database.
    If it exists, return it.
    If it doesn't exist, scrape it, save it to the database, and return it.
    Sign-in required (used by the product submission form) and rate limited.
    Validates URL against supported sources before processing.
    """
    url = payload.url
    if not url:
        raise HTTPException(status_code=400, detail="URL is required")

    url = url.strip()

    # If no scheme provided, default to https:// for scraper compatibility
    if "://" not in url:
        url = f"https://{url}"

    # Validate URL against supported sources
    domain = extract_domain(url)
    if not domain:
        raise HTTPException(status_code=400, detail="Invalid URL format")

    # Get supported sources from database
    try:
        supported_sources_response = db.table("supported_sources").select("domain, name").execute()
        supported_sources = (
            supported_sources_response.data if supported_sources_response.data else []
        )
    except Exception as e:
        # If supported_sources table doesn't exist or query fails, block to avoid silent bypass
        print(f"Warning: Could not query supported_sources table: {e}")
        raise HTTPException(
            status_code=400,
            detail="Supported sources configuration is unavailable; cannot process URL.",
        )

    # Check if domain is supported (block when no sources configured)
    if not supported_sources:
        raise HTTPException(status_code=400, detail="No supported sources are configured yet.")

    determined_source = find_source_for_domain(domain, supported_sources)
    if not determined_source:
        raise HTTPException(
            status_code=400,
            detail=f"URL domain is not supported. Supported domains are: {', '.join([s['domain'] for s in supported_sources])}",
        )

    def is_image_url(value: str | None) -> bool:
        if not value:
            return False
        v = value.lower()
        if v.startswith("data:image/"):
            return True
        return v.endswith((".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg"))

    async def get_access_token(platform: str) -> str | None:
        try:
            response = db.table("oauth_configs").select("access_token").eq("platform", platform).execute()
            if response.data:
                return (response.data[0] or {}).get("access_token")
        except Exception:
            return None
        return None

    async def build_adapter(source_key: str):
        if source_key == "github":
            token = await get_access_token("github")
            return GitHubSourceAdapter(db, access_token=token), None

        if source_key == "ravelry":
            token = await get_access_token("ravelry")
            if not token:
                return None, "Ravelry OAuth token not configured"
            return RavelrySourceAdapter(db, access_token=token), None

        if source_key == "thingiverse":
            token = await get_access_token("thingiverse")
            if not token:
                return None, "Thingiverse OAuth token not configured"
            return ThingiverseSourceAdapter(db, access_token=token), None

        return None, "Unsupported source for adapter"

    parsed = parse_minimal_candidate(url)
    if not parsed:
        return {
            "success": False,
            "message": "URL not supported by any scraper (adapter inquiry flow)",
        }

    source_key, canonical_url, minimal_candidate = parsed

    # First, check if product already exists in database
    existing = db.table("products").select("*").eq("source_url", canonical_url).limit(1).execute()
    if existing.data:
        product = existing.data[0]
        # Normalize fields for API response
        product["external_id"] = product.get("external_id")
        product["sourceUrl"] = product.get("source_url")
        resolved_image_url = resolve_image_value(db, product.get("image_id"))

        # Attach tags
        pt_rows = get_product_tag_rows(db, [product["id"]])
        tag_ids = [row["tag_id"] for row in pt_rows] if pt_rows else []
        tags_map = get_tags_map(db, tag_ids) if tag_ids else {}
        product["tags"] = [tags_map[tid] for tid in tag_ids if tid in tags_map]

        # Get owner IDs
        editors_response = (
            db.table("product_editors").select("user_id").eq("product_id", product["id"]).execute()
        )
        product["ownerIds"] = (
            [editor["user_id"] for editor in editors_response.data] if editors_response.data else []
        )

        # If the stored image is missing or not an image, attempt a light re-scrape to refresh media
        if not is_image_url(resolved_image_url):
            adapter, adapter_error = await build_adapter(source_key)
            if adapter:
                try:
                    context = ScrapeRunContext(mode=ScrapeMode.SINGLE_PRODUCT)
                    raw = await adapter.fetch_one(minimal_candidate, context)
                    if raw:
                        mapped = adapter.map_to_source_product(raw, context)
                        if mapped.image_url and is_image_url(mapped.image_url):
                            image_id = get_or_create_image_id(
                                db,
                                mapped.image_url,
                                alt_text=mapped.image_alt,
                            )
                            update_payload = {"image_id": image_id}
                            if mapped.image_alt:
                                update_payload["image_alt"] = mapped.image_alt
                            db.table("products").update(update_payload).eq("id", product["id"]).execute()
                except Exception as e:
                    print(f"Adapter refresh error: {e}")
                finally:
                    await adapter.close()

        return {"success": True, "product": product, "source": "database"}

    # Product does not exist; perform full adapter fetch now.
    adapter, adapter_error = await build_adapter(source_key)
    if not adapter:
        return {"success": False, "message": adapter_error or "Adapter unavailable for source"}

    try:
        context = ScrapeRunContext(mode=ScrapeMode.SINGLE_PRODUCT)
        raw = await adapter.fetch_one(minimal_candidate, context)
        if not raw:
            return {"success": False, "message": "Adapter could not fetch product details"}
        mapped = adapter.map_to_source_product(raw, context)
    finally:
        await adapter.close()

    # Save scraped product to database
    db_data = {
        "name": mapped.name,
        "description": mapped.description,
        "source_url": mapped.source_url or canonical_url,
        "image_id": get_or_create_image_id(
            db,
            mapped.image_url,
            alt_text=mapped.image_alt,
        ),
        "image_alt": mapped.image_alt,
        "source": determined_source or mapped.source,
        "external_id": mapped.external_id,
        "source_rating": mapped.source_rating,
        "source_rating_count": mapped.source_rating_count,
        "source_last_updated": mapped.source_last_updated,
        "external_data": mapped.external_data,
        "matched_search_terms": mapped.matched_search_terms,
        "scraped_at": mapped.fetched_at,
        # No created_by since this is a public scrape
    }

    # Remove None values
    db_insert = {k: v for k, v in db_data.items() if v is not None}
    # Ensure slug exists for Supabase; SQLite adapter also handles slugs but this keeps parity
    if "slug" not in db_insert or not db_insert.get("slug"):
        base = db_insert.get("name") or db_insert.get("source_url") or "product"
        db_insert["slug"] = normalize_to_snake_case(base) or "product"

    response = db.table("products").insert(db_insert).execute()

    if not response.data:
        return {"success": False, "message": "Failed to save scraped product to database"}

    # Get the saved product
    saved_product = response.data[0]
    saved_product["external_id"] = saved_product.get("external_id")
    saved_product["sourceUrl"] = saved_product.get("source_url")

    # Create tag relationships if provided
    if mapped.tags:
        set_product_tags(db, saved_product["id"], mapped.tags)

    # Attach tags for response
    pt_rows = get_product_tag_rows(db, [saved_product["id"]])
    tag_ids = [row["tag_id"] for row in pt_rows] if pt_rows else []
    tags_map = get_tags_map(db, tag_ids) if tag_ids else {}
    saved_product["tags"] = [tags_map[tid] for tid in tag_ids if tid in tags_map]

    # No owners since this is a public scrape
    saved_product["ownerIds"] = []

    return {"success": True, "product": saved_product, "source": "scraped"}


@router.get("/available", response_model=list[AvailableScraper])
async def get_available_scrapers(
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Scrapers the backend can run and how each one authenticates (admins and moderators).

    `is_authorized` says whether an access token is stored; the token itself is
    never returned. It is null for scrapers that don't use OAuth.
    """
    ensure_moderator_or_admin(current_user)

    authorized: set[str] = set()
    try:
        # Filter in the database so token values never leave it.
        rows = (
            db.table("oauth_configs")
            .select("platform")
            .not_.is_("access_token", "null")
            .neq("access_token", "")
            .execute()
            .data
            or []
        )
        authorized = {row["platform"] for row in rows}
    except Exception as exc:
        logger.warning("Could not read OAuth status for scraper list: %s", type(exc).__name__)

    return [
        AvailableScraper(
            name=info.name,
            label=info.label,
            requires_oauth=info.requires_oauth,
            oauth_optional=info.oauth_optional,
            has_search_terms=info.has_search_terms,
            is_authorized=(info.name in authorized) if info.uses_oauth else None,
        )
        for info in SCRAPERS
    ]


@router.get("/logs", response_model=list[ScrapingLogResponse])
async def get_scraping_logs(
    limit: int = Query(50, le=100),
    offset: int = Query(0, ge=0),
    source: str | None = None,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get scraping logs (admins and moderators)"""
    ensure_moderator_or_admin(current_user)
    query = db.table("scraping_logs").select("*")

    if source:
        query = query.eq("source", source)

    query = query.range(offset, offset + limit - 1).order("created_at", desc=True)

    response = query.execute()
    return response.data


class OAuthCallbackBody(BaseModel):
    code: str


@router.post("/oauth/{platform}/callback")
async def oauth_callback(
    platform: str,
    body: OAuthCallbackBody | None = Body(default=None),
    code: str | None = Query(default=None, deprecated=True),
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """
    Handle OAuth callback for scraper platforms
    Exchanges code for access token and stores it.
    The redirect_uri used here must match what is stored in oauth_configs,
    which must be the URI registered with the OAuth provider.

    Send the authorization code in a JSON body (`{"code": "..."}`). The `code`
    query parameter still works for older clients but ends up in access logs.
    """
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    code = (body.code if body else None) or code
    if not code:
        raise HTTPException(status_code=422, detail="Authorization code is required")

    # Get OAuth config for this platform
    config_response = db.table("oauth_configs").select("*").eq("platform", platform).execute()

    if not config_response.data:
        raise HTTPException(status_code=404, detail=f"OAuth config not found for {platform}")

    config = config_response.data[0]

    try:
        if platform == "ravelry":
            token_data = await ScraperOAuth.get_ravelry_token(
                client_id=config["client_id"],
                client_secret=config["client_secret"],
                code=code,
                redirect_uri=config["redirect_uri"],
            )
        elif platform == "thingiverse":
            token_data = await ScraperOAuth.get_thingiverse_token(
                client_id=config["client_id"],
                client_secret=config["client_secret"],
                code=code,
                redirect_uri=config["redirect_uri"],
            )
        else:
            raise HTTPException(status_code=400, detail=f"Unsupported platform: {platform}")

        if not token_data.get("access_token"):
            logger.error("OAuth token exchange returned no access_token for %s", platform)
            raise HTTPException(
                status_code=502,
                detail=f"OAuth token exchange returned no access token for {platform}",
            )

        # Providers return a relative `expires_in`; store an absolute timestamp so the
        # debug endpoint can report whether the token has expired.
        expires_at_from_expires_in = None
        if token_data.get("expires_in"):
            expires_at_from_expires_in = (
                datetime.now(UTC) + timedelta(seconds=int(token_data["expires_in"]))
            ).isoformat()

        # Store tokens securely (TODO: encrypt tokens)
        update_data = {
            "access_token": token_data.get("access_token"),
            "refresh_token": token_data.get("refresh_token"),
            "token_expires_at": token_data.get("expires_at") or expires_at_from_expires_in,
        }

        db.table("oauth_configs").update(update_data).eq("id", config["id"]).execute()

        return {"message": f"OAuth token saved for {platform}"}

    except HTTPException:
        raise
    except httpx.HTTPStatusError as exc:
        response_text = exc.response.text if exc.response is not None else str(exc)
        logger.error(
            "OAuth token exchange failed for %s with status %s: %s",
            platform,
            exc.response.status_code if exc.response is not None else "unknown",
            response_text,
        )
        raise HTTPException(
            status_code=400, detail=f"OAuth token exchange failed for {platform}"
        )
    except Exception as exc:
        raise server_error(f"Failed to save OAuth token for {platform}", exc, status_code=500)


@router.post("/oauth/{platform}/save-token")
async def save_oauth_token(
    platform: str,
    token_data: dict = Body(...),
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Save OAuth token from frontend (admin only)"""
    logger.info(
        f"save_oauth_token called with platform={platform}, token_data keys={list(token_data.keys())}"
    )

    if not current_user.get("role") == "admin":
        logger.warning(f"Non-admin user {current_user.get('id')} attempted to save token")
        raise HTTPException(status_code=403, detail="Admin access required")

    try:
        # Check if config exists, create if not
        logger.debug(f"Checking if oauth_configs exists for {platform}")
        config_response = db.table("oauth_configs").select("id").eq("platform", platform).execute()

        # Build update data with all provided fields
        update_data = {}
        if "client_id" in token_data:
            update_data["client_id"] = token_data["client_id"]
        if "client_secret" in token_data:
            update_data["client_secret"] = token_data["client_secret"]
        if "redirect_uri" in token_data:
            update_data["redirect_uri"] = token_data["redirect_uri"]
        if "access_token" in token_data:
            update_data["access_token"] = token_data["access_token"]
        if "refresh_token" in token_data:
            update_data["refresh_token"] = token_data["refresh_token"]

        if config_response.data:
            # Update existing config with all provided fields
            logger.info(
                f"Updating existing config for {platform} with fields: {list(update_data.keys())}"
            )
            db.table("oauth_configs").update(update_data).eq("platform", platform).execute()
        else:
            # Create new config with minimal data
            logger.info(f"Creating new config for {platform}")
            config_data = {
                "platform": platform,
                "client_id": token_data.get("client_id", ""),
                "client_secret": token_data.get("client_secret", ""),
                "redirect_uri": token_data.get("redirect_uri", ""),
                "access_token": token_data.get("access_token"),
                "refresh_token": token_data.get("refresh_token"),
            }
            db.table("oauth_configs").insert(config_data).execute()

        logger.info(f"Successfully saved token for {platform}")
        return {"message": f"Token saved for {platform}"}
    except Exception as e:
        # Database errors can quote the rejected row, so record only the error type.
        logger.error("Error saving token for %s: %s", platform, type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to save token") from None


# Only these stored columns may be sent to a client. Add new columns deliberately.
_PUBLIC_OAUTH_FIELDS = (
    "id",
    "platform",
    "client_id",
    "redirect_uri",
    "token_expires_at",
    "created_at",
    "updated_at",
)


def _oauth_config_status(config: dict) -> dict:
    """Describe a stored OAuth config without exposing its secrets or tokens."""
    return {
        **{field: config.get(field) for field in _PUBLIC_OAUTH_FIELDS},
        "has_client_secret": bool(config.get("client_secret")),
        "has_access_token": bool(config.get("access_token")),
        "has_refresh_token": bool(config.get("refresh_token")),
        "is_authorized": bool(config.get("access_token")),
    }


@router.get("/oauth/{platform}/config")
async def get_oauth_config(
    platform: str,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Get OAuth connection status for a platform (admin only).

    Secrets and tokens are never returned; ``has_*`` flags report whether they are stored.
    """
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    response = db.table("oauth_configs").select("*").eq("platform", platform).execute()

    if not response.data:
        raise HTTPException(status_code=404, detail=f"No OAuth config found for {platform}")

    return _oauth_config_status(response.data[0])


@router.get("/oauth/ravelry/debug")
async def get_ravelry_oauth_debug(
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Return safe diagnostics for Ravelry OAuth state (admin only).

    This endpoint intentionally excludes secrets/tokens and only reports
    booleans/timestamps/status information to aid backend debugging.
    """
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    response = (
        db.table("oauth_configs")
        .select(
            "platform,client_id,client_secret,redirect_uri,access_token,refresh_token,token_expires_at,updated_at,created_at"
        )
        .eq("platform", "ravelry")
        .limit(1)
        .execute()
    )

    if not response.data:
        return {
            "platform": "ravelry",
            "configured": False,
            "missing_fields": [
                "client_id",
                "client_secret",
                "redirect_uri",
                "access_token",
                "refresh_token",
            ],
            "ready_for_api_calls": False,
            "ready_for_refresh": False,
            "token_expired": None,
            "token_expires_at": None,
            "last_scrape_log": None,
        }

    cfg = response.data[0]
    has_client_id = bool(cfg.get("client_id"))
    has_client_secret = bool(cfg.get("client_secret"))
    has_redirect_uri = bool(cfg.get("redirect_uri"))
    has_access_token = bool(cfg.get("access_token"))
    has_refresh_token = bool(cfg.get("refresh_token"))

    missing_fields = []
    if not has_client_id:
        missing_fields.append("client_id")
    if not has_client_secret:
        missing_fields.append("client_secret")
    if not has_redirect_uri:
        missing_fields.append("redirect_uri")
    if not has_access_token:
        missing_fields.append("access_token")
    if not has_refresh_token:
        missing_fields.append("refresh_token")

    token_expires_at = cfg.get("token_expires_at")
    token_expired = None
    if token_expires_at:
        try:
            expires_dt = datetime.fromisoformat(str(token_expires_at).replace("Z", "+00:00"))
            token_expired = expires_dt <= datetime.now(UTC)
        except Exception:
            token_expired = None

    last_log_response = (
        db.table("scraping_logs")
        .select(
            "id,created_at,source,status,products_found,products_added,products_updated,error_message,duration_seconds"
        )
        .eq("source", "Ravelry")
        .order("created_at", desc=True)
        .limit(1)
        .execute()
    )

    if not last_log_response.data:
        # Backward compatibility for lowercase legacy source values.
        last_log_response = (
            db.table("scraping_logs")
            .select(
                "id,created_at,source,status,products_found,products_added,products_updated,error_message,duration_seconds"
            )
            .eq("source", "ravelry")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
        )

    return {
        "platform": "ravelry",
        "configured": True,
        "has_client_id": has_client_id,
        "has_client_secret": has_client_secret,
        "has_redirect_uri": has_redirect_uri,
        "has_access_token": has_access_token,
        "has_refresh_token": has_refresh_token,
        "missing_fields": missing_fields,
        "ready_for_api_calls": has_access_token,
        "ready_for_refresh": has_client_id and has_client_secret and has_refresh_token,
        "token_expires_at": token_expires_at,
        "token_expired": token_expired,
        "oauth_config_updated_at": cfg.get("updated_at"),
        "oauth_config_created_at": cfg.get("created_at"),
        "last_scrape_log": (last_log_response.data or [None])[0],
    }


@router.get("/oauth-configs", response_model=list[OAuthConfigResponse])
async def get_oauth_configs(
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Get OAuth configurations (admin only, without secrets)"""
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    response = (
        db.table("oauth_configs")
        .select("id,platform,client_id,redirect_uri,created_at,updated_at")
        .execute()
    )
    return response.data


@router.post("/oauth-configs", response_model=OAuthConfigResponse, status_code=201)
async def create_oauth_config(
    config: OAuthConfigCreate,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Create OAuth configuration (admin only)"""
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    config_data = config.model_dump()
    response = db.table("oauth_configs").insert(config_data).execute()

    if not response.data:
        raise HTTPException(status_code=400, detail="Failed to create OAuth config")

    return response.data[0]


@router.put("/oauth-configs/{platform}", response_model=OAuthConfigResponse)
async def update_oauth_config(
    platform: str,
    config: OAuthConfigUpdate,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Update OAuth configuration (admin only) - creates if doesn't exist"""
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    # Check if config exists
    existing = db.table("oauth_configs").select("*").eq("platform", platform).execute()

    update_data = config.model_dump(exclude_unset=True)

    if existing.data:
        # Update existing config
        response = db.table("oauth_configs").update(update_data).eq("platform", platform).execute()
    else:
        # Create new config if it doesn't exist
        create_data = {
            "platform": platform,
            "client_id": update_data.get("client_id", ""),
            "client_secret": update_data.get("client_secret", ""),
            "redirect_uri": update_data.get("redirect_uri", ""),
            **{
                k: v
                for k, v in update_data.items()
                if k not in ("client_id", "client_secret", "redirect_uri")
            },
        }
        response = db.table("oauth_configs").insert(create_data).execute()

    if not response.data:
        raise HTTPException(status_code=500, detail="Failed to save OAuth config")

    return response.data[0]


@router.delete("/oauth/{platform}/disconnect", status_code=204)
async def disconnect_oauth(
    platform: str,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Clear OAuth tokens for a platform (admin only) - preserves config for reconnect"""
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    # Check if config exists
    existing = db.table("oauth_configs").select("*").eq("platform", platform).execute()

    if not existing.data:
        raise HTTPException(status_code=404, detail=f"No OAuth config found for {platform}")

    # Clear tokens but preserve config fields (client_id, client_secret, redirect_uri)
    # This allows reconnecting without re-entering credentials
    update_data = {
        "access_token": None,
        "refresh_token": None,
        "token_expires_at": None,
    }

    db.table("oauth_configs").update(update_data).eq("platform", platform).execute()

    return None


ALLOWED_SEARCH_PLATFORMS = {
    "github": "github",
    "thingiverse": "thingiverse",
    "ravelry": "ravelry_pa_categories",
}


def _load_search_terms(db, platform: str, fallback: list[str]) -> list[str]:
    """Load search terms for a platform.

    Tries JSON array column 'search_terms' first. If missing (normalized schema),
    falls back to collecting rows from 'search_term' column.
    """
    # Try single-row JSON array
    try:
        row = (
            db.table("scraper_search_terms")
            .select("search_terms")
            .eq("platform", platform)
            .limit(1)
            .execute()
        )
        terms = (row.data or [{}])[0].get("search_terms") if row.data else None
        if isinstance(terms, list) and terms:
            return terms
    except Exception:
        pass
    # Fallback: one row per term
    try:
        resp = (
            db.table("scraper_search_terms")
            .select("search_term")
            .eq("platform", platform)
            .execute()
        )
        terms = [r.get("search_term") for r in (resp.data or []) if r.get("search_term")]
        if terms:
            return terms
    except Exception:
        pass
    return fallback


@router.get("/{platform}/search-terms", response_model=dict)
async def get_search_terms(
    platform: str,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Get current scraper search terms for a platform (admin only)."""
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    key = ALLOWED_SEARCH_PLATFORMS.get(platform)
    if not key:
        raise HTTPException(status_code=404, detail="Unsupported platform")

    fallback = (
        GitHubScraper.SEARCH_TERMS
        if platform == "github"
        else (
            ThingiverseScraper.SEARCH_TERMS
            if platform == "thingiverse"
            else RavelryScraper.PA_CATEGORIES
        )
    )

    try:
        terms = _load_search_terms(db, key, fallback)
        return {"search_terms": terms}
    except Exception as e:
        raise server_error("Failed to load search terms", e, status_code=500)


class UpdateSearchTermsRequest(BaseModel):
    search_terms: list[str]


class AddSearchTermRequest(BaseModel):
    search_term: str


@router.post("/{platform}/search-terms", response_model=dict)
async def update_search_terms(
    platform: str,
    request: UpdateSearchTermsRequest,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Update scraper search terms for a platform (admin only)."""
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    key = ALLOWED_SEARCH_PLATFORMS.get(platform)
    if not key:
        raise HTTPException(status_code=404, detail="Unsupported platform")

    # Validate search terms
    if not request.search_terms:
        raise HTTPException(status_code=400, detail="At least one search term is required")
    if len(request.search_terms) > 50:
        raise HTTPException(status_code=400, detail="Maximum 50 search terms allowed")
    for term in request.search_terms:
        if not term or not term.strip():
            raise HTTPException(status_code=400, detail="Search terms cannot be empty")
        if len(term) > 100:
            raise HTTPException(
                status_code=400, detail="Search terms must be 100 characters or less"
            )

    sanitized = [term.strip() for term in request.search_terms]

    # Persist using JSON array if available; otherwise fall back to normalized rows
    try:
        payload = {"platform": key, "search_terms": sanitized}
        db.table("scraper_search_terms").upsert(payload).execute()
    except Exception:
        # Fallback: normalized schema with one row per term
        try:
            # Clear existing terms for platform
            db.table("scraper_search_terms").delete().eq("platform", key).execute()
            # Insert each term as a separate row
            rows = [{"platform": key, "search_term": term} for term in sanitized]
            if rows:
                db.table("scraper_search_terms").insert(rows).execute()
        except Exception as e2:
            raise server_error("Failed to persist search terms", e2, status_code=500)

    # Update runtime variables for immediate effect
    if platform == "github":
        GitHubScraper.SEARCH_TERMS = sanitized
    elif platform == "thingiverse":
        ThingiverseScraper.SEARCH_TERMS = sanitized
    elif platform == "ravelry":
        RavelryScraper.PA_CATEGORIES = sanitized

    return {
        "success": True,
        "search_terms": sanitized,
        "message": f"Saved {len(sanitized)} search terms for {platform}.",
    }


@router.post("/{platform}/search-terms/add", response_model=dict)
async def add_search_term(
    platform: str,
    request: AddSearchTermRequest,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Append a single search term without replacing existing ones (admin only)."""
    if not current_user.get("role") == "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    key = ALLOWED_SEARCH_PLATFORMS.get(platform)
    if not key:
        raise HTTPException(status_code=404, detail="Unsupported platform")

    term = request.search_term.strip() if request.search_term else ""
    if not term:
        raise HTTPException(status_code=400, detail="Search term cannot be empty")
    if len(term) > 100:
        raise HTTPException(status_code=400, detail="Search terms must be 100 characters or less")

    # Load existing terms (supports both schemas)
    existing = _load_search_terms(db, key, [])
    if term in existing:
        return {"success": True, "search_terms": existing, "message": "Term already exists"}

    new_terms = existing + [term]

    # Try array upsert first
    try:
        payload = {"platform": key, "search_terms": new_terms}
        db.table("scraper_search_terms").upsert(payload).execute()
    except Exception:
        # Fallback to normalized rows: insert only the new term
        try:
            db.table("scraper_search_terms").insert(
                {"platform": key, "search_term": term}
            ).execute()
        except Exception as e2:
            raise server_error("Failed to persist search term", e2, status_code=500)

    # Update runtime variables for immediate effect
    if platform == "github":
        GitHubScraper.SEARCH_TERMS = new_terms
    elif platform == "thingiverse":
        ThingiverseScraper.SEARCH_TERMS = new_terms
    elif platform == "ravelry":
        RavelryScraper.PA_CATEGORIES = new_terms

    return {
        "success": True,
        "search_terms": new_terms,
        "message": f"Added search term to {platform}.",
    }


# Backwards compatibility routes for GitHub
@router.get("/github/search-terms", response_model=dict)
async def legacy_get_github_search_terms(
    current_user: dict = Depends(get_current_user), db=Depends(get_db)
):
    return await get_search_terms("github", current_user=current_user, db=db)


@router.post("/github/search-terms", response_model=dict)
async def legacy_update_github_search_terms(
    request: UpdateSearchTermsRequest,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    return await update_search_terms("github", request, current_user=current_user, db=db)
