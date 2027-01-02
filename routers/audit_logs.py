"""Admin-only endpoints for reading persistent account administration audit logs (#333)."""

from fastapi import APIRouter, Depends, Query

from services.auth import ensure_admin, get_current_user
from services.database import get_db

router = APIRouter(prefix="/api/admin/audit-logs", tags=["admin"])


@router.get("")
async def list_admin_audit_logs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List account administration audit log entries, newest first, with paging. Admin only."""
    ensure_admin(current_user)
    response = (
        db.table("admin_audit_logs")
        .select("*")
        .order("created_at", desc=True)
        .range(offset, offset + limit - 1)
        .execute()
    )
    entries = response.data or []
    return {
        "entries": entries,
        "limit": limit,
        "offset": offset,
        "count": len(entries),
    }
