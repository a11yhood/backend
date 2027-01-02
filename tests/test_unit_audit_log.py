"""Unit tests for persistent account administration audit log (#333)."""

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from routers import audit_logs, users
from services.audit_log import record_admin_audit_event

pytestmark = pytest.mark.unit

ADMIN = {"id": "admin-1", "username": "boss", "role": "admin"}


def test_record_admin_audit_event_inserts_expected_payload():
    db = MagicMock()
    ok = record_admin_audit_event(
        db,
        actor_user_id="admin-1",
        actor_username="boss",
        target_user_id="user-2",
        target_username="alice",
        action="ban",
        old_value="false",
        new_value="true",
        reason="spam",
    )
    assert ok is True
    db.table.assert_called_once_with("admin_audit_logs")
    inserted = db.table.return_value.insert.call_args.args[0]
    assert inserted["action"] == "ban"
    assert inserted["actor_user_id"] == "admin-1"
    assert inserted["target_user_id"] == "user-2"
    assert inserted["reason"] == "spam"


def test_list_admin_audit_logs_requires_admin():
    db = MagicMock()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            audit_logs.list_admin_audit_logs(
                limit=20,
                offset=0,
                db=db,
                current_user={"id": "u1", "role": "moderator"},
            )
        )
    assert exc.value.status_code == 403
    db.table.assert_not_called()


def test_list_admin_audit_logs_returns_newest_first_with_paging():
    rows = [
        {"id": "2", "action": "ban", "created_at": "2027-01-01T12:00:00Z"},
        {"id": "1", "action": "role_change", "created_at": "2027-01-01T11:00:00Z"},
    ]
    db = MagicMock()
    (
        db.table.return_value.select.return_value.order.return_value.range.return_value.execute.return_value
    ) = SimpleNamespace(data=rows)

    result = asyncio.run(
        audit_logs.list_admin_audit_logs(limit=25, offset=50, db=db, current_user=ADMIN)
    )

    assert result == {"entries": rows, "limit": 25, "offset": 50, "count": 2}
    db.table.return_value.select.return_value.order.assert_called_once_with(
        "created_at", desc=True
    )
    db.table.return_value.select.return_value.order.return_value.range.assert_called_once_with(
        50, 74
    )


def test_ban_unban_delete_and_role_change_write_audit_entries(monkeypatch):
    target = {"id": "user-2", "username": "alice", "role": "user", "banned": False}
    monkeypatch.setattr(users, "_get_user_by_identifier", lambda _db, _id: target)

    recorded: list[dict] = []
    monkeypatch.setattr(
        users,
        "record_admin_audit_event",
        lambda _db, **kwargs: recorded.append(kwargs) or True,
    )

    db = MagicMock()
    db.rpc.return_value.execute.return_value = SimpleNamespace(
        data={**target, "role": "moderator"}
    )

    asyncio.run(users.update_user_role("alice", users.RoleUpdate(role="moderator"), db=db, current_user=ADMIN))
    asyncio.run(users.ban_user("alice", users.BanUpdate(banned=True, reason="spam"), db=db, current_user=ADMIN))
    asyncio.run(users.ban_user("alice", users.BanUpdate(banned=False), db=db, current_user=ADMIN))
    asyncio.run(users.delete_user("alice", db=db, current_user=ADMIN))

    assert [r["action"] for r in recorded] == ["role_change", "ban", "unban", "delete"]
    assert recorded[0]["old_value"] == "user"
    assert recorded[0]["new_value"] == "moderator"
    assert recorded[1]["reason"] == "spam"
    assert recorded[3]["new_value"] == "deleted"


def test_audit_log_migration_enforces_rls_and_persists_after_user_deletion():
    migration_path = (
        Path(__file__).resolve().parent.parent
        / "migrations"
        / "20270101_create_admin_audit_logs.sql"
    )
    sql = migration_path.read_text()
    non_comment_sql = "\n".join(
        line for line in sql.splitlines() if not line.lstrip().startswith("--")
    )
    assert "ENABLE ROW LEVEL SECURITY" in non_comment_sql
    assert "ON DELETE CASCADE" not in non_comment_sql.upper()
    assert "FOR SELECT" in non_comment_sql
    assert "public.is_admin()" in non_comment_sql
    assert "REVOKE ALL ON public.admin_audit_logs FROM PUBLIC, anon, authenticated" in non_comment_sql
