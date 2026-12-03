"""
User activity tracking routes.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from models.activities import UserActivityCreate, UserActivityResponse
from services.auth import get_current_user
from services.database import get_db
from services.http_errors import server_error
from services.timestamps import normalize_timestamp_fields

router = APIRouter(prefix="/api/activities", tags=["activities"])


def _looks_like_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except Exception:
        return False


def _resolve_product_id(db, product_identifier: str | None) -> str | None:
    """Resolve a product UUID or slug to canonical products.id for FK-safe inserts."""
    if not product_identifier:
        return None

    identifier = str(product_identifier).strip()
    if not identifier:
        return None

    if _looks_like_uuid(identifier):
        by_id = db.table("products").select("id").eq("id", identifier).limit(1).execute()
        if by_id.data:
            return by_id.data[0]["id"]

    by_slug = db.table("products").select("id").eq("slug", identifier).limit(1).execute()
    if by_slug.data:
        return by_slug.data[0]["id"]

    raise HTTPException(status_code=400, detail="Invalid product_id: product not found")


@router.post("", response_model=UserActivityResponse, status_code=201)
async def log_user_activity(
    activity: UserActivityCreate,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Log a user activity event"""
    activity_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    timestamp_iso = activity.timestamp.astimezone(UTC).isoformat()

    resolved_product_id = _resolve_product_id(db, activity.product_id)

    activity_data = {
        "id": activity_id,
        "user_id": current_user["id"],
        "type": activity.type,
        "product_id": resolved_product_id,
        "timestamp": timestamp_iso,
        "activity_metadata": activity.metadata,  # Use activity_metadata column name
        "created_at": now.isoformat(),
    }

    try:
        response = db.table("user_activities").insert(activity_data).execute()
    except HTTPException:
        raise
    except Exception as exc:
        logger = logging.getLogger(__name__)
        logger.error("Failed to log activity", exc_info=True)
        raise server_error("Failed to log activity", exc, status_code=400)

    if not response.data:
        raise HTTPException(status_code=400, detail="Failed to log activity")

    # Map activity_metadata back to metadata for the response
    result = response.data[0]
    if "activity_metadata" in result:
        result["metadata"] = result.pop("activity_metadata")

    return normalize_timestamp_fields(result)


def _can_view_all_activities(current_user: dict) -> bool:
    return current_user.get("role") in {"admin", "moderator"}


@router.get("", response_model=list[UserActivityResponse])
async def get_activities(
    user_id: str | None = None,
    activity_type: str | None = Query(None, alias="type"),
    product_id: str | None = None,
    limit: int = Query(50, le=100),
    offset: int = Query(0, ge=0),
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get activities with optional filters.

    Sign-in required. Admins and moderators may read anyone's activities;
    everyone else sees only their own.
    """
    query = db.table("user_activities").select("*")

    if not _can_view_all_activities(current_user):
        if user_id and user_id != current_user["id"]:
            raise HTTPException(status_code=403, detail="You can only view your own activities")
        user_id = current_user["id"]

    if user_id:
        query = query.eq("user_id", user_id)

    if activity_type:
        query = query.eq("type", activity_type)

    if product_id:
        query = query.eq("product_id", product_id)

    query = query.range(offset, offset + limit - 1).order("timestamp", desc=True)

    response = query.execute()

    # Map activity_metadata back to metadata for all activities
    activities = response.data or []
    for activity in activities:
        if "activity_metadata" in activity:
            activity["metadata"] = activity.pop("activity_metadata")

    return normalize_timestamp_fields(activities)


@router.get("/{activity_id}", response_model=UserActivityResponse)
async def get_activity(
    activity_id: str,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get a specific activity by ID (own activities only, unless admin or moderator)."""
    response = db.table("user_activities").select("*").eq("id", activity_id).execute()

    if not response.data:
        raise HTTPException(status_code=404, detail="Activity not found")

    activity = response.data[0]
    if not _can_view_all_activities(current_user) and activity.get("user_id") != current_user["id"]:
        # Same answer as a missing activity, so IDs can't be probed.
        raise HTTPException(status_code=404, detail="Activity not found")
    if "activity_metadata" in activity:
        activity["metadata"] = activity.pop("activity_metadata")

    return normalize_timestamp_fields(activity)


@router.post("/cleanup", response_model=dict)
async def cleanup_old_activities(
    days_to_keep: int = 90,
    db=Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Clean up activities older than specified days (admin only)"""
    # This is an admin-only maintenance function
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")

    cutoff_iso = (datetime.now(UTC) - timedelta(days=days_to_keep)).isoformat()

    # Delete activities older than cutoff using TIMESTAMPTZ comparison.
    db.table("user_activities").delete().lt("timestamp", cutoff_iso).execute()

    return {"success": True, "message": f"Cleaned up activities older than {days_to_keep} days"}
