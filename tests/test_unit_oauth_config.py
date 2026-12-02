"""Unit tests for OAuth credential handling."""

import json
import logging

import pytest
from fastapi import HTTPException

from routers import scrapers as scrapers_router

pytestmark = pytest.mark.unit

ADMIN = {"id": "admin-1", "role": "admin"}
SECRETS = {
    "client_secret": "stored-client-secret",
    "access_token": "stored-access-token",
    "refresh_token": "stored-refresh-token",
}


class _Response:
    def __init__(self, data):
        self.data = data


class _Db:
    def __init__(self, rows, fail_writes=False):
        self.rows, self.fail_writes, self.writing = rows, fail_writes, False

    def table(self, _):
        self.writing = False
        return self

    def select(self, *_):
        return self

    def eq(self, *_):
        return self

    def update(self, _):
        self.writing = True
        return self

    def insert(self, _):
        self.writing = True
        return self

    def execute(self):
        if self.writing and self.fail_writes:
            raise RuntimeError(f"row rejected: {SECRETS}")
        return _Response(self.rows)


def _stored_row(**overrides):
    return {
        "id": "c1",
        "platform": "ravelry",
        "client_id": "public-client-id",
        "redirect_uri": "https://example.com/admin",
        "token_expires_at": None,
        "some_future_column": "stored-future-secret",
        **SECRETS,
        **overrides,
    }


async def test_config_reports_status_without_secrets():
    result = await scrapers_router.get_oauth_config("ravelry", ADMIN, _Db([_stored_row()]))

    assert result["client_id"] == "public-client-id"
    assert result["has_client_secret"] is True
    assert result["has_access_token"] is True
    assert result["has_refresh_token"] is True
    assert result["is_authorized"] is True
    assert "stored-" not in json.dumps(result)


async def test_config_reports_missing_values():
    row = _stored_row(client_secret="", access_token=None, refresh_token=None)

    result = await scrapers_router.get_oauth_config("ravelry", ADMIN, _Db([row]))

    assert result["has_client_secret"] is False
    assert result["is_authorized"] is False


async def test_config_requires_admin():
    with pytest.raises(HTTPException) as exc:
        await scrapers_router.get_oauth_config(
            "ravelry", {"id": "u", "role": "moderator"}, _Db([_stored_row()])
        )

    assert exc.value.status_code == 403


@pytest.mark.parametrize("rows", [[], [{"id": "c1"}]], ids=["insert", "update"])
async def test_saving_never_logs_or_returns_secrets(rows, caplog):
    caplog.set_level(logging.DEBUG)
    payload = {"client_id": "public-client-id", **SECRETS}

    await scrapers_router.save_oauth_token("ravelry", payload, ADMIN, _Db(rows))
    with pytest.raises(HTTPException) as exc:
        await scrapers_router.save_oauth_token(
            "ravelry", payload, ADMIN, _Db(rows, fail_writes=True)
        )

    assert "stored-" not in caplog.text
    assert "stored-" not in str(exc.value.detail)
