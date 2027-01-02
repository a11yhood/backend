"""Unit tests for preventing removal of the last admin (#335)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from routers import users

pytestmark = pytest.mark.unit

ADMIN = {"id": "admin-1", "username": "only_admin", "role": "admin"}


def _patch_target(monkeypatch, target_row: dict):
    monkeypatch.setattr(users, "_get_user_by_identifier", lambda db, identifier: target_row)


def test_self_demotion_of_last_admin_returns_400(monkeypatch):
    """When the DB function refuses removing the last admin, the API returns 400 with a clear message."""
    _patch_target(monkeypatch, ADMIN)
    db = MagicMock()
    db.rpc.return_value.execute.side_effect = Exception(
        "P0001: Cannot remove the last admin"
    )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            users.update_user_role(
                "only_admin",
                users.RoleUpdate(role="user"),
                db=db,
                current_user=ADMIN,
            )
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "Cannot remove the last admin"


def test_demotion_succeeds_when_other_admins_exist(monkeypatch):
    """Demoting an admin succeeds when the DB function allows it (other admins exist)."""
    other_admin = {"id": "admin-2", "username": "second_admin", "role": "admin"}
    _patch_target(monkeypatch, other_admin)
    db = MagicMock()
    db.rpc.return_value.execute.return_value = SimpleNamespace(
        data={
            "id": "admin-2",
            "username": "second_admin",
            "role": "moderator",
            "avatar_url": None,
            "email": "second@example.com",
            "display_name": "Second Admin",
            "created_at": "2026-01-01T00:00:00Z",
        }
    )

    result = asyncio.run(
        users.update_user_role(
            "second_admin",
            users.RoleUpdate(role="moderator"),
            db=db,
            current_user=ADMIN,
        )
    )

    assert result["role"] == "moderator"
    db.rpc.assert_called_once_with(
        "admin_update_user_role",
        {"admin_user_id": "admin-1", "target_user_id": "admin-2", "new_role": "moderator"},
    )


def test_last_admin_migration_enforces_lock_and_revokes_public_grants():
    """Verify the SQL migration serializes demotions and keeps EXECUTE revoked from public roles."""
    migration_path = (
        Path(__file__).resolve().parent.parent
        / "migrations"
        / "20270101_prevent_removing_last_admin.sql"
    )
    sql = migration_path.read_text()

    assert "pg_advisory_xact_lock" in sql
    assert "Cannot remove the last admin" in sql
    assert "REVOKE EXECUTE ON FUNCTION public.admin_update_user_role" in sql
    assert "FROM PUBLIC, anon, authenticated" in sql
