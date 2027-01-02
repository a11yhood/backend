"""User request management endpoints.

Handles user requests for elevated privileges and product ownership:
- Moderator status requests
- Admin status requests (reviewed by admins only)
- Product management/ownership requests
- Collection editor requests and requests to add a product to a collection

Security: Regular users see their own requests, plus the requests they may review for
collections they own or edit; moderators/admins see all.
All approvals/rejections logged with reviewer ID and timestamp.
"""

import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from config import get_settings
from routers.collections import (
    _can_edit_collection,
    _existing_product_ids_in_collection,
    _get_next_entry_position,
)
from services.audit_log import record_admin_audit_event
from services.auth import get_current_user
from services.database import get_db, wait_for_row_visibility
from services.http_errors import server_error
from services.sources import extract_domain
from services.supported_sources_cache import invalidate_supported_sources_cache
from services.timestamps import ApiTimestamp, OptionalApiTimestamp

router = APIRouter(prefix="/api/requests", tags=["requests"])


class UserRequestCreate(BaseModel):
    type: str  # 'moderator', 'admin', 'product-ownership', 'source-domain', 'collection-ownership', 'collection-add-product'
    product_id: str | None = None
    collection_id: str | None = None
    reason: str | None = Field(
        default=None,
        description="Canonical request explanation field.",
    )
    message: str | None = Field(
        default=None,
        description="Deprecated compatibility alias for reason.",
        deprecated=True,
    )

    @model_validator(mode="after")
    def normalize_reason(self):
        # Keep reason canonical while allowing legacy clients to send message.
        if not self.reason and self.message:
            self.reason = self.message
        return self


class UserRequestResponse(BaseModel):
    id: str
    user_id: str
    type: str
    status: str
    product_id: str | None = None
    collection_id: str | None = None
    reason: str | None = Field(
        default=None,
        description="Canonical request explanation field.",
    )
    message: str | None = Field(
        default=None,
        description="Deprecated compatibility alias mirroring reason.",
        deprecated=True,
    )
    reviewed_by: str | None = None
    reviewed_at: OptionalApiTimestamp = None
    created_at: ApiTimestamp
    updated_at: ApiTimestamp


class UserRequestUpdate(BaseModel):
    status: str  # 'approved' or 'rejected'


def _to_response_row(row: dict) -> dict:
    response = dict(row)
    if response.get("reason") and not response.get("message"):
        response["message"] = response["reason"]
    return response


@router.get("/", response_model=list[UserRequestResponse])
def get_user_requests(
    status: str | None = None,
    type: str | None = None,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """
    Get user requests with role-based filtering.

    Security: Regular users see their own requests, plus requests they may review for
    collections they own or edit (owners: editor and add-product requests; editors:
    add-product requests only). Moderators and admins see all requests.
    """

    def build_query():
        q = db.table("user_requests").select("*")
        if status:
            q = q.eq("status", status)
        if type:
            q = q.eq("type", type)
        return q

    # Moderators and admins can see all requests
    user_role = current_user.get("role", "user")
    if user_role in ["admin", "moderator"]:
        response = build_query().order("created_at", desc=True).execute()
        return [_to_response_row(row) for row in (response.data or [])]

    # Regular users see their own requests, plus requests they can review
    # for collections they own or edit.
    rows = {
        row["id"]: row
        for row in (build_query().eq("user_id", current_user["id"]).execute().data or [])
    }
    reviewable = _reviewable_collections(db, current_user["id"])
    collection_ids = list(reviewable)
    # One query per chunk, not per collection, so owning many collections stays cheap.
    for start in range(0, len(collection_ids), 100):
        chunk = collection_ids[start : start + 100]
        for row in build_query().in_("collection_id", chunk).execute().data or []:
            if row["type"] == "collection-add-product" or (
                row["type"] == "collection-ownership" and reviewable.get(row["collection_id"])
            ):
                rows[row["id"]] = row

    ordered = sorted(rows.values(), key=lambda r: r.get("created_at") or "", reverse=True)
    return [_to_response_row(row) for row in ordered]


@router.get("/me", response_model=list[UserRequestResponse])
def get_my_requests(
    status: str | None = None,
    type: str | None = None,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """
    Get current user's requests. Provides a dedicated user dashboard endpoint.
    """
    query = db.table("user_requests").select("*").eq("user_id", current_user["id"])

    # Filter by status if provided
    if status:
        query = query.eq("status", status)

    # Filter by type if provided
    if type:
        query = query.eq("type", type)

    query = query.order("created_at", desc=True)

    response = query.execute()
    return [_to_response_row(row) for row in (response.data or [])]


@router.post("/", response_model=UserRequestResponse, status_code=201)
def create_user_request(
    request: UserRequestCreate, current_user: dict = Depends(get_current_user), db=Depends(get_db)
):
    """
    Create a new user request.
    """
    # Validate request type
    valid_types = [
        "moderator",
        "admin",
        "product-ownership",
        "source-domain",
        "collection-ownership",
        "collection-add-product",
    ]
    if request.type not in valid_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid request type. Must be one of: {', '.join(valid_types)}",
        )

    # Product management requests must have a product_id
    if request.type == "product-ownership" and not request.product_id:
        raise HTTPException(
            status_code=400, detail="Product management requests must include a product_id"
        )

    # Collection management requests must have a collection_id
    if request.type == "collection-ownership" and not request.collection_id:
        raise HTTPException(
            status_code=400, detail="Collection ownership requests must include a collection_id"
        )

    if request.type == "collection-add-product" and (
        not request.collection_id or not request.product_id
    ):
        raise HTTPException(
            status_code=400,
            detail="Add-to-collection requests must include a collection_id and a product_id",
        )

    if request.type in COLLECTION_REQUEST_TYPES:
        if not wait_for_row_visibility(
            db,
            "collections",
            "id",
            request.collection_id,
            select="id",
        ):
            raise HTTPException(status_code=404, detail="Collection not found")

    if request.type == "collection-add-product":
        if not wait_for_row_visibility(db, "products", "id", request.product_id, select="id"):
            raise HTTPException(status_code=404, detail="Product not found")
        _validate_add_product_request(db, request, current_user)

    if request.type == "product-ownership" and request.product_id:
        if not wait_for_row_visibility(db, "products", "id", request.product_id, select="id"):
            raise HTTPException(status_code=404, detail="Product not found")

    # Source-domain requests must have a reason with a valid domain
    if request.type == "source-domain":
        if not request.reason or not request.reason.strip():
            raise HTTPException(
                status_code=400,
                detail="Source-domain requests must include a reason with domain information (e.g., 'Domain: example.com')",
            )

        # Try to extract domain from reason
        domain = None
        try:
            for line in str(request.reason).splitlines():
                if line.lower().startswith("domain:"):
                    domain = line.split(":", 1)[1].strip().lower()
                    break
        except Exception as e:
            raise server_error("Error parsing domain from reason", e, status_code=400)

        if not domain:
            raise HTTPException(
                status_code=400,
                detail="Reason must include 'Domain: <domain>' (e.g., 'Domain: example.com')",
            )

        # Validate domain format - extract_domain removes www. prefix and validates
        try:
            validated_domain = extract_domain(f"https://{domain}")
            if not validated_domain:
                raise HTTPException(status_code=400, detail=f"Invalid domain format: {domain}")
        except HTTPException:
            raise
        except Exception as e:
            raise server_error("Domain validation error", e, status_code=400)

    # Check if user already has a pending request of this type
    existing_query = (
        db.table("user_requests")
        .select("*")
        .eq("user_id", current_user["id"])
        .eq("type", request.type)
        .eq("status", "pending")
    )

    if request.type == "product-ownership":
        existing_query = existing_query.eq("product_id", request.product_id)
    elif request.type == "collection-ownership":
        existing_query = existing_query.eq("collection_id", request.collection_id)
    elif request.type == "collection-add-product":
        existing_query = existing_query.eq("collection_id", request.collection_id).eq(
            "product_id", request.product_id
        )

    existing_response = existing_query.execute()

    if existing_response.data:
        raise HTTPException(
            status_code=400, detail=f"You already have a pending {request.type} request"
        )

    # Create the request
    now = datetime.now(UTC)
    request_data = {
        "user_id": current_user["id"],
        "type": request.type,
        "status": "pending",
        "product_id": request.product_id,
        "collection_id": request.collection_id,
        "reason": request.reason,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }

    try:
        response = db.table("user_requests").insert(request_data).execute()
    except Exception as e:
        import logging

        logger = logging.getLogger(__name__)
        message = str(e)

        # Test environments can rarely hit a stale cleanup window where the authenticated
        # user row is briefly absent when inserting dependent rows. Recreate and retry once.
        if "user_requests_user_id_fkey" in message:
            user_id = current_user.get("id")
            if user_id:
                user_seed = {
                    "id": user_id,
                    "github_id": current_user.get("github_id") or f"rehydrated-{user_id[:8]}",
                    "username": current_user.get("username") or f"user_{user_id[:8]}",
                    "display_name": current_user.get("username") or "Rehydrated User",
                    "email": current_user.get("email") or f"{user_id[:8]}@a11yhood.test",
                    "role": current_user.get("role") or "user",
                }
                try:
                    if request_data.get("product_id"):
                        wait_for_row_visibility(
                            db,
                            "products",
                            "id",
                            request_data["product_id"],
                            select="id",
                        )
                    if request_data.get("collection_id"):
                        wait_for_row_visibility(
                            db,
                            "collections",
                            "id",
                            request_data["collection_id"],
                            select="id",
                        )
                    db.table("users").upsert(user_seed, on_conflict="id").execute()
                    response = db.table("user_requests").insert(request_data).execute()
                except Exception as retry_exc:
                    logger.error(
                        f"Error creating user request after user rehydrate: {retry_exc}",
                        exc_info=True,
                    )
                    raise server_error("Failed to create request", retry_exc, status_code=500)
            else:
                logger.error(f"Error creating user request: {message}", exc_info=True)
                raise HTTPException(status_code=500, detail="Failed to create request")
        else:
            logger.error(f"Error creating user request: {message}", exc_info=True)
            raise HTTPException(status_code=500, detail="Failed to create request")

    if not response.data:
        raise HTTPException(status_code=500, detail="Failed to create request")

    created_request = response.data[0]
    created_request = (
        wait_for_row_visibility(db, "user_requests", "id", created_request["id"]) or created_request
    )
    created_request = _approve_if_unowned(db, created_request)

    return _to_response_row(created_request)


ROLE_REQUEST_TYPES = {"admin", "moderator"}
COLLECTION_REQUEST_TYPES = {"collection-ownership", "collection-add-product"}


def _validate_add_product_request(db, request: UserRequestCreate, current_user: dict) -> None:
    """Reject add-to-collection requests that would be pointless or unauthorized."""
    collection_rows = (
        db.table("collections")
        .select("id, user_id, is_public")
        .eq("id", request.collection_id)
        .limit(1)
        .execute()
        .data
    )
    collection = collection_rows[0] if collection_rows else None
    if not collection:
        raise HTTPException(status_code=404, detail="Collection not found")
    if not collection.get("is_public") and not _can_edit_collection(db, collection, current_user):
        # Don't reveal private collections to people who can't see them.
        raise HTTPException(status_code=404, detail="Collection not found")
    if _can_edit_collection(db, collection, current_user):
        raise HTTPException(
            status_code=400,
            detail="You can edit this collection, so you can add the product directly",
        )
    if request.product_id in _existing_product_ids_in_collection(db, request.collection_id):
        raise HTTPException(status_code=409, detail="Product is already in this collection")


def _append_product_to_collection(
    db, collection_id: str, product_id: str, attempts: int = 3
) -> None:
    """Append a product to a collection, tolerating concurrent writers.

    `collection_entries` has a unique (collection_id, position) index and the next
    position is computed here, so two writers can pick the same position and one
    insert fails. On failure, look again: if the product is now present (another
    reviewer added it) that is success; otherwise retry with a fresh position.
    """
    for attempt in range(1, attempts + 1):
        if product_id in _existing_product_ids_in_collection(db, collection_id):
            return  # Idempotent: already present, nothing to add.
        try:
            db.table("collection_entries").insert(
                {
                    "collection_id": collection_id,
                    "kind": "product",
                    "position": _get_next_entry_position(db, collection_id),
                    "label": None,
                    "product_id": product_id,
                    "collection_ref_id": None,
                    "blog_post_id": None,
                    "query_json": None,
                }
            ).execute()
        except Exception:
            if attempt == attempts:
                raise
            logging.warning(
                "Collection entry insert conflicted; retrying (attempt %s of %s)",
                attempt,
                attempts,
                exc_info=True,
            )
            continue
        db.table("collections").update({"updated_at": datetime.now(UTC).isoformat()}).eq(
            "id", collection_id
        ).execute()
        return


def _reviewable_collections(db, user_id: str) -> dict[str, bool]:
    """Collections whose requests this user may review, mapped to whether they own it.

    Owners review editor requests and add-product requests; editors review
    add-product requests only (editors can't manage other editors).
    """
    result: dict[str, bool] = {}
    editor_rows = (
        db.table("collection_editors").select("collection_id").eq("user_id", user_id).execute()
    )
    for row in editor_rows.data or []:
        result[row["collection_id"]] = False
    owned = db.table("collections").select("id").eq("user_id", user_id).execute()
    for row in owned.data or []:
        result[row["id"]] = True
    return result


def _can_review_request(current_user: dict, request_data: dict, db) -> bool:
    user_role = current_user.get("role", "user")
    if user_role in ["admin", "moderator"]:
        return True

    request_type = request_data.get("type")
    if request_type not in COLLECTION_REQUEST_TYPES:
        return False

    collection_id = request_data.get("collection_id")
    if not collection_id:
        return False

    collection_rows = (
        db.table("collections").select("id, user_id").eq("id", collection_id).limit(1).execute()
    )
    if not collection_rows.data:
        return False
    collection = collection_rows.data[0]
    if collection.get("user_id") == current_user["id"]:
        return True

    # Editors may approve additions to their collection, but not new editors.
    return request_type == "collection-add-product" and _can_edit_collection(
        db, collection, current_user
    )


def _is_unowned_product(db, product_id: str) -> bool:
    """Return True for a product with no creator and no editors that is not banned."""
    product = (
        db.table("products").select("created_by, banned").eq("id", product_id).limit(1).execute()
    )
    if not product.data or product.data[0].get("created_by") or product.data[0].get("banned"):
        return False
    editors = (
        db.table("product_editors")
        .select("user_id")
        .eq("product_id", product_id)
        .limit(1)
        .execute()
    )
    return not editors.data


def _approve_if_unowned(db, request_row: dict) -> dict:
    """Grant a product-ownership request at once when nobody owns the product.

    An approved request with no reviewer records that approval was automatic.
    """
    if request_row.get("type") != "product-ownership":
        return request_row
    if not _is_unowned_product(db, request_row["product_id"]):
        return request_row

    # Grant first, so a failure leaves the request pending for manual review.
    _grant_permission(db, request_row)
    now = datetime.now(UTC).isoformat()
    try:
        updated = (
            db.table("user_requests")
            .update({"status": "approved", "reviewed_at": now, "updated_at": now})
            .eq("id", request_row["id"])
            .execute()
        )
        if updated.data:
            return updated.data[0]
        logging.error("Automatic approval matched no request: id=%s", request_row["id"])
    except Exception:
        logging.exception("Automatic approval failed: id=%s", request_row["id"])

    # The approval was not recorded, so take back the access it would have granted.
    db.table("product_editors").delete().eq("product_id", request_row["product_id"]).eq(
        "user_id", request_row["user_id"]
    ).execute()
    return request_row


@router.patch("/{request_id}", response_model=UserRequestResponse)
def update_user_request(
    request_id: str,
    update: UserRequestUpdate,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """
    Update a user request (approve/reject). Admin or moderator only.
    """
    # Validate status
    if update.status not in ["approved", "rejected"]:
        raise HTTPException(status_code=400, detail="Status must be 'approved' or 'rejected'")

    # Get the request
    request_response = db.table("user_requests").select("*").eq("id", request_id).execute()

    if not request_response.data:
        raise HTTPException(status_code=404, detail="Request not found")

    request_data = request_response.data[0]

    if not _can_review_request(current_user, request_data, db):
        raise HTTPException(
            status_code=403,
            detail="Admin or moderator access required (collection owners and editors can review requests for their collections)",
        )

    user_role = current_user.get("role", "user")

    # Role requests are decided by admins only (approve or reject); moderators can't
    # grant roles and shouldn't be able to dismiss requests for them either.
    if request_data.get("type") in ROLE_REQUEST_TYPES and user_role != "admin":
        raise HTTPException(status_code=403, detail="Only admins can review role requests")

    # A request is decided once.
    if request_data.get("status") != "pending":
        raise HTTPException(status_code=409, detail="Request has already been reviewed")

    now = datetime.now(UTC)
    update_data = {
        "status": update.status,
        "reviewed_by": current_user["id"],
        "reviewed_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }

    # Claim the request first, only while it is still pending, so two reviewers
    # can't both decide it and a rejection can never be followed by a grant.
    response = (
        db.table("user_requests")
        .update(update_data)
        .eq("id", request_id)
        .eq("status", "pending")
        .execute()
    )

    if not response.data:
        raise HTTPException(status_code=409, detail="Request has already been reviewed")

    if update.status == "approved":
        try:
            _grant_permission(db, request_data, reviewer_id=current_user["id"])
        except Exception:
            # Nothing was granted, so put the request back for another attempt.
            db.table("user_requests").update(
                {
                    "status": "pending",
                    "reviewed_by": None,
                    "reviewed_at": None,
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            ).eq("id", request_id).execute()
            raise

    updated_request = response.data[0]
    updated_request = (
        wait_for_row_visibility(db, "user_requests", "id", updated_request["id"]) or updated_request
    )
    return _to_response_row(updated_request)


def _grant_permission(db, request_data: dict, reviewer_id: str | None = None):
    """Grant permission based on approved request"""
    user_id = request_data["user_id"]
    request_type = request_data["type"]

    if request_type == "product-ownership":
        wait_for_row_visibility(db, "products", "id", request_data["product_id"], select="id")
        wait_for_row_visibility(db, "users", "id", user_id, select="id")
        # Atomic and idempotent: safe under concurrent approvals.
        owner_data = {
            "product_id": request_data["product_id"],
            "user_id": user_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
        db.table("product_editors").upsert(
            owner_data,
            on_conflict="product_id,user_id",
        ).execute()

    elif request_type == "collection-ownership":
        collection_id = request_data.get("collection_id")
        if not collection_id:
            return

        wait_for_row_visibility(db, "collections", "id", collection_id, select="id")
        wait_for_row_visibility(db, "users", "id", user_id, select="id")

        # Atomic and idempotent: safe under concurrent approvals.
        owner_data = {
            "collection_id": collection_id,
            "user_id": user_id,
            "created_at": datetime.now(UTC).isoformat(),
        }
        db.table("collection_editors").upsert(
            owner_data,
            on_conflict="collection_id,user_id",
        ).execute()

    elif request_type == "collection-add-product":
        collection_id = request_data.get("collection_id")
        product_id = request_data.get("product_id")
        if not collection_id or not product_id:
            # The collection or product was deleted after the request was made.
            raise HTTPException(
                status_code=409, detail="The collection or product no longer exists"
            )
        _append_product_to_collection(db, collection_id, product_id)

    elif request_type in ["moderator", "admin"]:
        # Prefer the admin_update_user_role RPC to satisfy DB trigger/policy checks.
        try:
            if reviewer_id:
                db.rpc(
                    "admin_update_user_role",
                    {
                        "admin_user_id": reviewer_id,
                        "target_user_id": user_id,
                        "new_role": request_type,
                    },
                ).execute()
            else:
                db.table("users").update({"role": request_type}).eq("id", user_id).execute()
        except Exception:
            # Fall back to direct update only in TEST_MODE (test setups may not have the RPC).
            settings = get_settings()
            if not settings.TEST_MODE:
                logging.exception(
                    "admin_update_user_role RPC failed in production; role update skipped",
                    extra={"user_id": user_id, "request_type": request_type},
                )
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to update user role to '{request_type}': RPC unavailable",
                )
            try:
                db.table("users").update({"role": request_type}).eq("id", user_id).execute()
            except Exception:
                # Do not fail the overall approval if role update fails, but log for investigation.
                logging.exception(
                    "Failed to update user role during permission grant",
                    extra={"user_id": user_id, "request_type": request_type},
                )

                return

            logging.exception(
                "admin_update_user_role RPC failed; fallback direct role update succeeded",
                extra={"user_id": user_id, "request_type": request_type},
            )

        record_admin_audit_event(
            db,
            actor_user_id=reviewer_id,
            target_user_id=user_id,
            target_username=request_data.get("user_name"),
            action="role_change",
            old_value="user",
            new_value=request_type,
            reason=f"Approved {request_type} request {request_data.get('id', '')}".strip(),
        )

    elif request_type == "source-domain":
        # Auto-add supported source domain if not present
        try:
            reason = request_data.get("reason") or ""
            domain = None
            # Try to parse a line like "Domain: example.com"
            for line in str(reason).splitlines():
                if line.lower().startswith("domain:"):
                    domain = line.split(":", 1)[1].strip().lower()
                    break
            if not domain:
                return

            # Normalize domain by removing www. prefix (consistent with extract_domain)
            if domain.startswith("www."):
                domain = domain[4:]

            # If exists, skip; else create with name = domain
            existing = (
                db.table("supported_sources").select("*").eq("domain", domain).limit(1).execute()
            )
            if existing.data:
                return

            # Generate minimal record
            now = datetime.now(UTC).isoformat()
            data = {
                "domain": domain,
                "name": domain,
                "created_at": now,
                "updated_at": now,
            }
            db.table("supported_sources").insert(data).execute()
            invalidate_supported_sources_cache()
        except Exception:
            # Do not fail the approval action if auto-add fails
            pass


@router.delete("/{request_id}")
def delete_user_request(
    request_id: str, current_user: dict = Depends(get_current_user), db=Depends(get_db)
):
    """
    Delete a user request. Users can delete their own pending requests.
    Admins can delete any request.
    """
    # Get the request
    request_response = db.table("user_requests").select("*").eq("id", request_id).execute()

    if not request_response.data:
        raise HTTPException(status_code=404, detail="Request not found")

    request_data = request_response.data[0]

    # Check permissions
    is_owner = request_data["user_id"] == current_user["id"]
    is_pending = request_data["status"] == "pending"
    is_admin = current_user.get("role") == "admin"

    if not (is_admin or (is_owner and is_pending)):
        raise HTTPException(status_code=403, detail="You can only delete your own pending requests")

    db.table("user_requests").delete().eq("id", request_id).execute()

    return {"message": "Request deleted successfully"}
