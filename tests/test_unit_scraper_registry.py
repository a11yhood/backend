"""Unit tests for the scraper registry and the /api/scrapers/available endpoint."""

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from main import app
from models.scrapers import ScraperSource
from services.auth import get_current_user
from services.database import get_db
from services.scraper_registry import (
    SCRAPER_NAMES,
    SCRAPERS,
    get_scraper,
    is_scraper,
    requires_oauth,
    uses_oauth,
)

pytestmark = pytest.mark.unit

ADMIN = {"id": "admin-1", "role": "admin"}
MODERATOR = {"id": "mod-1", "role": "moderator"}
USER = {"id": "user-1", "role": "user"}


def _get_available(user=None, oauth_rows=None, db_error=False, db=None):
    db = db or MagicMock()
    # Every chained filter returns the same query, ending in .execute()
    query = db.table.return_value.select.return_value
    query.not_.is_.return_value = query
    query.neq.return_value = query
    execute = query.execute
    if db_error:
        execute.side_effect = RuntimeError("db down")
    else:
        execute.return_value.data = oauth_rows or []
    app.dependency_overrides[get_db] = lambda: db
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    try:
        return TestClient(app, raise_server_exceptions=False).get("/api/scrapers/available")
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


def test_registry_and_trigger_enum_list_the_same_scrapers():
    """Adding a scraper must update both, so the trigger endpoint accepts it."""
    assert {member.value for member in ScraperSource} == set(SCRAPER_NAMES)


def test_every_scraper_has_a_run_method():
    from services.scrapers import ScraperService

    for info in SCRAPERS:
        assert hasattr(ScraperService, f"scrape_{info.name}"), info.name


def test_registry_helpers():
    assert is_scraper("github") and not is_scraper("abledata")
    assert requires_oauth("ravelry") and requires_oauth("thingiverse")
    assert not requires_oauth("github") and uses_oauth("github")
    assert not uses_oauth("unknown") and get_scraper("unknown") is None


def test_available_needs_sign_in():
    assert _get_available().status_code in (401, 403)


def test_available_refuses_regular_users():
    assert _get_available(user=USER).status_code == 403


@pytest.mark.parametrize("viewer", [ADMIN, MODERATOR])
def test_available_lists_scrapers_with_auth_status(viewer):
    db = MagicMock()
    response = _get_available(user=viewer, oauth_rows=[{"platform": "ravelry"}], db=db)
    assert response.status_code == 200
    by_name = {row["name"]: row for row in response.json()}
    assert set(by_name) == set(SCRAPER_NAMES)
    assert by_name["ravelry"]["requires_oauth"] is True
    assert by_name["ravelry"]["is_authorized"] is True
    assert by_name["thingiverse"]["is_authorized"] is False
    assert by_name["github"]["oauth_optional"] is True
    assert by_name["github"]["requires_oauth"] is False
    # Only platform names are read from the database, never token values.
    db.table.return_value.select.assert_called_once_with("platform")


def test_available_still_lists_scrapers_when_status_lookup_fails():
    response = _get_available(user=ADMIN, db_error=True)
    assert response.status_code == 200
    assert {row["name"] for row in response.json()} == set(SCRAPER_NAMES)
    assert all(row["is_authorized"] is False for row in response.json() if row["requires_oauth"])
