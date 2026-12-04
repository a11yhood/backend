"""TEST_MODE must never open a database client for a project that is not allowlisted."""

from types import SimpleNamespace

import pytest

import database_adapter
from services.db_safety import (
    allowed_test_project_refs,
    assert_test_mode_database_allowed,
    project_ref_from_url,
)

pytestmark = pytest.mark.unit

TEST_REF = "testprojectrefaaaaaaa"
PROD_REF = "prodprojectrefbbbbbbb"


def _settings(url, test_mode=True, allowed=TEST_REF):
    return SimpleNamespace(
        SUPABASE_URL=url,
        SUPABASE_KEY="key",
        SUPABASE_POSTGREST_TIMEOUT=10,
        TEST_MODE=test_mode,
        ALLOWED_TEST_PROJECT_REFS=allowed,
    )


@pytest.mark.parametrize(
    "url,expected",
    [
        (f"https://{TEST_REF}.supabase.co", TEST_REF),
        (f"{TEST_REF}.supabase.co", TEST_REF),
        (f"https://{TEST_REF}.supabase.co/rest/v1", TEST_REF),
        ("https://api.example.org", None),
        (f"https://{TEST_REF}.supabase.co.evil.com", None),
        (f"https://{TEST_REF}.evil.com/.supabase.co", None),
        (f"https://a.{TEST_REF}.supabase.co", None),
        ("", None),
        (None, None),
    ],
)
def test_project_ref_from_url(url, expected):
    assert project_ref_from_url(url) == expected


def test_allowed_refs_are_trimmed_and_split():
    assert allowed_test_project_refs(_settings("x", allowed=" a , b,,c ")) == ["a", "b", "c"]
    assert allowed_test_project_refs(_settings("x", allowed="")) == []


def test_allowlisted_project_is_allowed():
    assert_test_mode_database_allowed(_settings(f"https://{TEST_REF}.supabase.co"))


def test_production_project_is_refused_in_test_mode():
    with pytest.raises(PermissionError) as exc:
        assert_test_mode_database_allowed(_settings(f"https://{PROD_REF}.supabase.co"))
    assert PROD_REF in str(exc.value)


def test_empty_allowlist_refuses_everything():
    with pytest.raises(PermissionError):
        assert_test_mode_database_allowed(_settings(f"https://{TEST_REF}.supabase.co", allowed=""))


def test_custom_domain_cannot_slip_past_the_allowlist():
    with pytest.raises(PermissionError):
        assert_test_mode_database_allowed(_settings("https://api.example.org"))


def test_spoofed_supabase_hostname_is_refused():
    with pytest.raises(PermissionError):
        assert_test_mode_database_allowed(_settings(f"https://{TEST_REF}.supabase.co.evil.com"))


def test_normal_mode_is_not_restricted():
    assert_test_mode_database_allowed(
        _settings(f"https://{PROD_REF}.supabase.co", test_mode=False, allowed="")
    )


def test_adapter_never_creates_a_client_for_a_refused_project(monkeypatch):
    created = []
    monkeypatch.setattr(database_adapter, "create_client", lambda *a, **k: created.append(a))
    with pytest.raises(PermissionError):
        database_adapter.DatabaseAdapter(_settings(f"https://{PROD_REF}.supabase.co"))
    assert created == []


def test_adapter_creates_a_client_for_an_allowlisted_project(monkeypatch):
    created = []
    monkeypatch.setattr(database_adapter, "create_client", lambda *a, **k: created.append(a) or object())
    database_adapter.DatabaseAdapter(_settings(f"https://{TEST_REF}.supabase.co"))
    assert len(created) == 1
