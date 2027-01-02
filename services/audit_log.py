"""Persistent audit logging for account administration actions (#333)."""

import logging
from typing import Literal

logger = logging.getLogger(__name__)

AuditAction = Literal["role_change", "ban", "unban", "delete"]


def record_admin_audit_event(
    db,
    *,
    actor_user_id: str | None,
    actor_username: str | None = None,
    target_user_id: str | None,
    target_username: str | None = None,
    action: AuditAction,
    old_value: str | None = None,
    new_value: str | None = None,
    reason: str | None = None,
) -> bool:
    """Persist an account administration audit entry.

    Best-effort: logs a warning on failure so an un-migrated dev DB or transient
    database issue does not roll back or mask the primary admin action.
    """
    payload = {
        "actor_user_id": actor_user_id,
        "actor_username": actor_username,
        "target_user_id": target_user_id,
        "target_username": target_username,
        "action": action,
        "old_value": old_value,
        "new_value": new_value,
        "reason": reason,
    }
    try:
        db.table("admin_audit_logs").insert(payload).execute()
        return True
    except Exception as exc:
        logger.warning(
            "Failed to persist admin audit log action=%s target=%s: %s",
            action,
            target_user_id,
            exc,
        )
        return False
