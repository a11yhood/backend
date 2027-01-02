"""Unit tests for load-url slug uniqueness (#341) and 500 CORS headers."""

from types import SimpleNamespace

import pytest
from starlette.requests import Request

import routers.scrapers as scrapers_router
from services.error_handler import handle_exception


class _FakeTableQuery:
    def __init__(self, table_name: str, db: "_FakeDb"):
        self._table_name = table_name
        self._db = db
        self._filters: list[tuple[str, object]] = []
        self._insert_payload: dict | None = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, column: str, value: object):
        self._filters.append((column, value))
        return self

    def limit(self, _n: int):
        return self

    def insert(self, payload: dict):
        self._insert_payload = dict(payload)
        return self

    def execute(self):
        if self._insert_payload is not None:
            if self._table_name == "products":
                slug = self._insert_payload.get("slug")
                if any(row.get("slug") == slug for row in self._db.products):
                    raise RuntimeError(f"duplicate key value violates unique constraint: {slug}")
                row = {"id": f"prod-{len(self._db.products) + 1}", **self._insert_payload}
                self._db.products.append(row)
                return SimpleNamespace(data=[row])
            return SimpleNamespace(data=[self._insert_payload])

        if self._table_name == "products":
            rows = self._db.products
        elif self._table_name == "supported_sources":
            rows = [{"domain": "github.com", "name": "github"}]
        elif self._table_name == "oauth_configs":
            rows = []
        else:
            rows = []

        for col, val in self._filters:
            rows = [r for r in rows if r.get(col) == val]
        return SimpleNamespace(data=list(rows))


class _FakeDb:
    def __init__(self, products: list[dict] | None = None):
        self.products: list[dict] = list(products or [])

    def table(self, name: str) -> _FakeTableQuery:
        return _FakeTableQuery(name, self)


class _FakeGitHubAdapter:
    def __init__(self, *args, **kwargs):
        pass

    async def fetch_one(self, candidate, _context):
        url = candidate.get("url") or candidate.get("html_url") or candidate.get("source_url")
        return {"url": url, "external_id": candidate.get("external_id") or candidate.get("full_name")}

    def map_to_source_product(self, raw, _context):
        repo_name = raw["url"].rstrip("/").split("/")[-1]
        return SimpleNamespace(
            name=repo_name,
            description="A screen reader MCP server",
            source="github",
            source_url=raw["url"],
            external_id=raw["external_id"],
            image_url=None,
            image_alt=None,
            source_rating=None,
            source_rating_count=None,
            source_last_updated=None,
            external_data=None,
            matched_search_terms=None,
            fetched_at=None,
            tags=[],
        )

    async def close(self):
        pass


def _make_request(origin: str | None = None) -> Request:
    headers = []
    if origin is not None:
        headers.append((b"origin", origin.encode("utf-8")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/scrapers/load-url",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_load_url_assigns_unique_slug_when_repo_name_collides(monkeypatch):
    """Loading two repos with the same name from different owners gets distinct slugs."""
    db = _FakeDb()

    monkeypatch.setattr(
        scrapers_router,
        "find_source_for_domain",
        lambda _db, _domain: {"name": "github"},
    )
    monkeypatch.setattr(scrapers_router, "GitHubSourceAdapter", _FakeGitHubAdapter)
    monkeypatch.setattr(scrapers_router, "get_or_create_image_id", lambda *_a, **_kw: None)
    monkeypatch.setattr(scrapers_router, "get_product_tag_rows", lambda *_a, **_kw: [])
    monkeypatch.setattr(scrapers_router, "get_tags_map", lambda *_a, **_kw: {})
    monkeypatch.setattr(scrapers_router.limiter, "enabled", False)

    req = _make_request()
    user = {"id": "user-1", "role": "user"}

    first = await scrapers_router.load_url(
        request=req,
        payload=scrapers_router.LoadUrlRequest(url="https://github.com/marlon-sousa/screen-readers-mcp"),
        db=db,
        current_user=user,
    )
    assert first["success"] is True
    assert first["product"]["slug"] == "screen-readers-mcp"

    second = await scrapers_router.load_url(
        request=req,
        payload=scrapers_router.LoadUrlRequest(url="https://github.com/leodreizzen/screen-readers-mcp"),
        db=db,
        current_user=user,
    )
    assert second["success"] is True
    assert second["product"]["slug"] == "screen-readers-mcp-2"
    assert len(db.products) == 2


@pytest.mark.unit
@pytest.mark.asyncio
async def test_handle_exception_sets_cors_headers_for_allowed_and_regex_origins(monkeypatch):
    """500 responses include CORS headers for exact and regex-allowed origins."""
    from config import settings

    monkeypatch.setattr(settings, "CORS_ORIGINS", "https://a11yhood.org")
    monkeypatch.setattr(
        settings,
        "CORS_ORIGIN_REGEX",
        r"^https://a11yhood-[a-z0-9-]+\.vercel\.app$",
    )

    resp_exact = await handle_exception(_make_request("https://a11yhood.org"), RuntimeError("boom"))
    assert resp_exact.status_code == 500
    assert resp_exact.headers.get("access-control-allow-origin") == "https://a11yhood.org"
    assert resp_exact.headers.get("vary") == "Origin"

    resp_regex = await handle_exception(
        _make_request("https://a11yhood-preview-123.vercel.app"), RuntimeError("boom")
    )
    assert resp_regex.status_code == 500
    assert (
        resp_regex.headers.get("access-control-allow-origin")
        == "https://a11yhood-preview-123.vercel.app"
    )

    resp_denied = await handle_exception(_make_request("https://evil.example"), RuntimeError("boom"))
    assert resp_denied.status_code == 500
    assert "access-control-allow-origin" not in resp_denied.headers
