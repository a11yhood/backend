"""Unit tests for log access, upload limits, URL sanitizing and error messages."""

import io
import logging
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.datastructures import UploadFile

import main as main_module
from main import app
from routers.images import MAX_UPLOAD_BYTES
from routers.users import ProfileUpdate, UserAccountCreate
from services.auth import get_current_user
from services.database import get_db
from services.http_errors import server_error
from services.sanitizer import sanitize_url

pytestmark = pytest.mark.unit

ADMIN = {"id": "admin-1", "role": "admin"}
MODERATOR = {"id": "mod-1", "role": "moderator"}
USER = {"id": "user-1", "role": "user"}


def _call(method, path, user=None, db=None, **kwargs):
    app.dependency_overrides[get_db] = lambda: db or MagicMock()
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    try:
        return getattr(TestClient(app, raise_server_exceptions=False), method)(path, **kwargs)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


# --- log and schedule access ------------------------------------------------

STAFF_ONLY = ["/api/scrapers/logs", "/api/scraping-logs", "/api/scrapers/schedule"]


@pytest.mark.parametrize("path", STAFF_ONLY)
def test_staff_endpoints_need_sign_in(path):
    assert _call("get", path).status_code in (401, 403)


@pytest.mark.parametrize("path", STAFF_ONLY)
def test_staff_endpoints_refuse_regular_users(path):
    assert _call("get", path, user=USER).status_code == 403


@pytest.mark.parametrize("path", ["/api/scrapers/logs", "/api/scraping-logs"])
@pytest.mark.parametrize("viewer", [ADMIN, MODERATOR])
def test_staff_can_read_scraping_logs(path, viewer):
    db = MagicMock()
    query = db.table.return_value.select.return_value
    query.range.return_value.order.return_value.execute.return_value.data = []
    assert _call("get", path, user=viewer, db=db).status_code == 200


def test_schedule_error_does_not_leak_details(monkeypatch):
    def boom():
        raise RuntimeError("postgres://user:secret@host/db exploded")

    monkeypatch.setattr(main_module, "get_scheduled_scraper_service", boom)
    response = _call("get", "/api/scrapers/schedule", user=ADMIN)
    assert response.status_code == 200
    assert "secret" not in response.text
    assert response.json()["status"] == "error"


# --- upload size -------------------------------------------------------------


def test_upload_reads_at_most_one_byte_past_the_limit(monkeypatch):
    sizes = []
    original = UploadFile.read

    async def recording_read(self, size=-1):
        sizes.append(size)
        return await original(self, size)

    monkeypatch.setattr(UploadFile, "read", recording_read)
    body = b"\x89PNG\r\n\x1a\n" + b"0" * (MAX_UPLOAD_BYTES + 5000)
    response = _call(
        "post",
        "/api/images/upload",
        user=ADMIN,
        files={"file": ("big.png", io.BytesIO(body), "image/png")},
    )
    assert response.status_code == 413
    assert response.json()["detail"]["max_bytes"] == MAX_UPLOAD_BYTES
    assert sizes == [MAX_UPLOAD_BYTES + 1]


# --- URL sanitizing -----------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("https://example.com/a", "https://example.com/a"),
        ("http://example.com", "http://example.com"),
        ("example.com/page", "https://example.com/page"),
        ("example.com:8080", "https://example.com:8080"),
        ("example.com:8080/page", "https://example.com:8080/page"),
        ("  https://example.com  ", "https://example.com"),
        ("", ""),
        (None, None),
    ],
)
def test_sanitize_url_keeps_web_addresses(value, expected):
    assert sanitize_url(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "java\tscript:alert(1)",
        "java\nscript:alert(1)",
        "\x01javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "ftp://example.com/x",
        "https://",
        "//evil.example/x",
    ],
)
def test_sanitize_url_rejects_everything_else(value):
    assert sanitize_url(value) is None


def test_profile_website_is_sanitized_or_rejected():
    assert ProfileUpdate(website="example.com").website == "https://example.com"
    assert ProfileUpdate(website="").website == ""
    assert ProfileUpdate(website="   ").website == ""
    with pytest.raises(ValidationError):
        ProfileUpdate(website="java\tscript:alert(1)")


def test_unusable_avatar_is_dropped_not_rejected():
    assert UserAccountCreate(username="a", avatar_url="javascript:alert(1)").avatar_url is None
    ok = UserAccountCreate(username="a", avatar_url="https://avatars.example/a.png")
    assert ok.avatar_url == "https://avatars.example/a.png"


# --- error messages ------------------------------------------------------------


def test_server_error_logs_the_cause_but_returns_only_the_message(caplog):
    cause = RuntimeError("duplicate key value violates constraint users_pkey")
    with caplog.at_level(logging.ERROR):
        error = server_error("Failed to do the thing", cause, status_code=502)
    assert error.status_code == 502
    assert error.detail == "Failed to do the thing"
    assert "users_pkey" in caplog.text


def test_activity_failure_does_not_leak_database_error():
    db = MagicMock()
    db.table.return_value.insert.return_value.execute.side_effect = RuntimeError(
        "insert into user_activities failed: connection string postgres://secret"
    )
    response = _call(
        "post", "/api/activities", user=USER, db=db, json={"type": "rating", "metadata": {}, "timestamp": "2026-01-01T00:00:00+00:00"}
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Failed to log activity"


# --- OAuth callback code -----------------------------------------------------


def _callback(monkeypatch, user=ADMIN, **kwargs):
    from routers import scrapers as scrapers_router

    seen = {}

    async def fake_token(**params):
        seen.update(params)
        return {"access_token": "tok", "refresh_token": "ref"}

    monkeypatch.setattr(scrapers_router.ScraperOAuth, "get_ravelry_token", fake_token)
    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [
        {"id": "c1", "client_id": "id", "client_secret": "s", "redirect_uri": "https://x/cb"}
    ]
    response = _call("post", "/api/scrapers/oauth/ravelry/callback", user=user, db=db, **kwargs)
    return response, seen


def test_oauth_code_is_accepted_in_a_json_body(monkeypatch):
    response, seen = _callback(monkeypatch, json={"code": "from-body"})
    assert response.status_code == 200
    assert seen["code"] == "from-body"


def test_oauth_code_in_query_still_works_for_older_clients(monkeypatch):
    response, seen = _callback(monkeypatch, params={"code": "from-query"})
    assert response.status_code == 200
    assert seen["code"] == "from-query"


def test_oauth_callback_needs_a_code(monkeypatch):
    response, seen = _callback(monkeypatch)
    assert response.status_code == 422
    assert seen == {}


def test_oauth_callback_is_admin_only(monkeypatch):
    response, seen = _callback(monkeypatch, user=USER, json={"code": "x"})
    assert response.status_code == 403
    assert seen == {}


def test_server_error_keeps_message_and_logs_the_exception(caplog):
    import logging

    import routers.scrapers as scrapers

    exc = RuntimeError("secret-internal-detail")
    with caplog.at_level(logging.ERROR):
        err = scrapers.server_error("Failed to save OAuth token for ravelry", exc, status_code=500)
    assert err.detail == "Failed to save OAuth token for ravelry"
    assert "secret-internal-detail" not in err.detail
    assert any(r.exc_info for r in caplog.records)
