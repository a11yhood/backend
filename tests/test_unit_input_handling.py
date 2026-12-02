"""Unit tests for search filters, URL parsing, image redirects and secret checks."""

from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from main import app
from routers import dev as dev_router
from routers import scrapers as scrapers_router
from services import dev_mode
from services.auth import get_current_user
from services.database import get_db
from services.product_queries import apply_product_filters, quote_filter_value

pytestmark = pytest.mark.unit


# --- search filter ---------------------------------------------------------


class _Query:
    def __init__(self):
        self.or_clause = None

    def or_(self, clause):
        self.or_clause = clause
        return self

    def eq(self, *_):
        return self


def _or_clause_for(search: str) -> str:
    query = _Query()
    apply_product_filters(
        query,
        None,
        {"search": search, "include_banned": True},
        search_tag_lookup=lambda *_: set(),
    )
    return query.or_clause


def test_search_term_is_quoted():
    assert _or_clause_for("braille") == (
        'name.ilike."%braille%",description.ilike."%braille%"'
    )


@pytest.mark.parametrize(
    "term",
    ["a,id.eq.1", "x),(y", 'quote"here', "back\\slash", "50%,banned.eq.false", "a.b(c)"],
)
def test_search_term_cannot_add_filter_clauses(term):
    clause = _or_clause_for(term)
    quoted = quote_filter_value(f"%{term}%")
    assert clause == f"name.ilike.{quoted},description.ilike.{quoted}"


def test_quote_filter_value_escapes_quotes_and_backslashes():
    assert quote_filter_value('a"b\\c') == '"a\\"b\\\\c"'


# --- load-url parsing ------------------------------------------------------

parse = scrapers_router.parse_minimal_candidate


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/owner/repo", ("github", "https://github.com/owner/repo")),
        ("http://www.github.com/owner/repo.git/", ("github", "https://github.com/owner/repo")),
        ("https://github.com/owner/repo/issues?x=1", ("github", "https://github.com/owner/repo")),
        (
            "https://www.ravelry.com/patterns/library/some-pattern?x=1",
            ("ravelry", "https://www.ravelry.com/patterns/library/some-pattern"),
        ),
        (
            "https://thingiverse.com/thing:123/files",
            ("thingiverse", "https://www.thingiverse.com/thing:123"),
        ),
    ],
)
def test_supported_urls_are_recognized(url, expected):
    parsed = parse(url)
    assert (parsed[0], parsed[1]) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/?next=https://github.com/owner/repo",
        "https://evil.example/https://github.com/owner/repo",
        "https://github.com.evil.example/owner/repo",
        "https://evil-github.com/owner/repo",
        "https://user@github.com/owner/repo",
        "https://github.com:8443/owner/repo",
        "ftp://github.com/owner/repo",
        "https://github.com/owner",
        "https://evil.example/thing:123",
        "https://thingiverse.com.evil.example/thing:123",
        "https://ravelry.com/patterns/library",
        "not a url",
    ],
)
def test_lookalike_urls_are_rejected(url):
    assert parse(url) is None


def test_load_url_requires_sign_in():
    db = MagicMock()
    app.dependency_overrides[get_db] = lambda: db
    try:
        response = TestClient(app).post("/api/scrapers/load-url", json={"url": "https://github.com/a/b"})
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert response.status_code in (401, 403)
    db.table.assert_not_called()


def test_load_url_is_rate_limited():
    db = MagicMock()
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: {"id": "u1", "role": "user"}
    try:
        client = TestClient(app)
        statuses = [
            client.post("/api/scrapers/load-url", json={"url": ""}).status_code for _ in range(25)
        ]
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)
    assert 429 in statuses
    assert statuses[0] == 400


# --- image redirects -------------------------------------------------------


def _get_image(canonical_url: str):
    row = {"canonical_url": canonical_url, "image_data_base64": None, "mime_type": None}
    db = MagicMock()
    query = db.table.return_value.select.return_value.eq.return_value.limit.return_value
    query.execute.return_value.data = [row]
    app.dependency_overrides[get_db] = lambda: db
    try:
        return TestClient(app).get("/api/images/img-1", follow_redirects=False)
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.parametrize("url", ["https://example.com/a.png", "http://example.com/a.png"])
def test_external_image_urls_redirect(url):
    response = _get_image(url)
    assert response.status_code == 307
    assert response.headers["location"] == url


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "//evil.example/a.png",
        "/\\evil.example/a.png",
        "https://user:pw@example.com/a.png",
        "https://example.com/a\r\nSet-Cookie: x=1",
        "https://example.com/a\x7f.png",
        "ftp://example.com/a.png",
    ],
)
def test_unsafe_image_urls_do_not_redirect(url):
    response = _get_image(url)
    assert response.status_code == 404
    assert "location" not in response.headers


# --- secret comparisons ----------------------------------------------------


def test_cron_secret(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "s3cret")
    scrapers_router._require_cron_secret("Bearer s3cret")
    for bad in (None, "", "Bearer wrong", "s3cret", "Bearer s3cret ", "Bearer s3cré"):
        with pytest.raises(HTTPException) as err:
            scrapers_router._require_cron_secret(bad)
        assert err.value.status_code == 401


def test_dev_test_run_token(monkeypatch):
    class _Settings:
        DEV_TEST_AUTH_SECRET = "token-1"

    monkeypatch.setattr(dev_mode, "load_settings_from_env", lambda: _Settings())
    monkeypatch.setattr(dev_mode, "get_settings", lambda: _Settings(), raising=False)
    dev_mode.verify_test_token("token-1")
    for bad in (None, "", "token-2", "tókén-1"):
        with pytest.raises(HTTPException) as err:
            dev_mode.verify_test_token(bad)
        assert err.value.status_code == 401


def test_dev_test_auth_secret(monkeypatch):
    class _Settings:
        DEV_TEST_AUTH_SECRET = "token-1"
        ENVIRONMENT = "development"

    monkeypatch.setattr(dev_router, "load_settings_from_env", lambda: _Settings())
    dev_router._require_dev_test_auth_secret("token-1")
    for bad in (None, "", "token-2", "tókén-1"):
        with pytest.raises(HTTPException) as err:
            dev_router._require_dev_test_auth_secret(bad)
        assert err.value.status_code == 403
