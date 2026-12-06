"""Suggested tags with human review (#510).

Suggestions are computed when asked for, from the product's name and
description (see ``services/tag_suggester.py``); they are not stored. Only a
person's decision is stored, in ``tag_suggestion_reviews``: accepting adds the
tag to the product, rejecting stops it being suggested again. One decision per
product and tag, so a suggestion is never reviewed twice.

Anyone signed in may review. Reviewing is the only way this lets someone who
isn't an editor change a product's tags, and only to add a suggested tag.
"""

import logging
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from services.auth import get_current_user
from services.database import get_db
from services.http_errors import server_error
from services.limiter import limiter
from services.tag_suggester import METHOD, suggest_tags, tag_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/products", tags=["tag-suggestions"])

REVIEWS_TABLE = "tag_suggestion_reviews"


class TagSuggestionResponse(BaseModel):
    tag: str
    field: str = Field(description="Where the words were found: name or description")
    matched_text: str = Field(description="The words that suggested the tag")
    method: str = METHOD


class TagSuggestionsResponse(BaseModel):
    product_id: str
    suggestions: list[TagSuggestionResponse]


class TagSuggestionReviewCreate(BaseModel):
    tag: str = Field(min_length=1, max_length=100)
    decision: Literal["accepted", "rejected"]


class TagSuggestionReviewResponse(BaseModel):
    product_id: str
    tag: str
    decision: str
    tags: list[str] = Field(description="The product's tags after the review")


def _load_product(db, product_id: str) -> dict:
    try:
        rows = (
            db.table("products")
            .select("id, name, description, banned")
            .eq("id", product_id)
            .limit(1)
            .execute()
            .data
        )
    except Exception:
        # A malformed id makes PostgREST reject the uuid filter.
        rows = []
    if not rows:
        raise HTTPException(status_code=404, detail="Product not found")
    return rows[0]


def _product_tags(db, product_id: str) -> list[dict]:
    """The product's tags as rows with id and name."""
    links = (
        db.table("product_tags").select("tag_id").eq("product_id", product_id).execute().data or []
    )
    tag_ids = [row["tag_id"] for row in links if row.get("tag_id")]
    if not tag_ids:
        return []
    return db.table("tags").select("id, name").in_("id", tag_ids).execute().data or []


def _reviewed_tags(db, product_id: str) -> list[str]:
    rows = (
        db.table(REVIEWS_TABLE).select("tag_name").eq("product_id", product_id).execute().data or []
    )
    return [row["tag_name"] for row in rows if row.get("tag_name")]


def _current_suggestions(db, product: dict) -> list:
    return suggest_tags(
        product.get("name") or "",
        product.get("description") or "",
        existing_tags=[row["name"] for row in _product_tags(db, product["id"])],
        reviewed_tags=_reviewed_tags(db, product["id"]),
    )


def _tag_id_for(db, name: str) -> str:
    """Id of the tag with this name, ignoring case and spacing; created if missing."""
    key = tag_key(name)
    candidates = db.table("tags").select("id, name").ilike("name", name).execute().data or []
    for row in candidates:
        if tag_key(row["name"]) == key:
            return row["id"]
    try:
        created = db.table("tags").insert({"name": name}).execute().data
        if created:
            return created[0]["id"]
    except Exception:
        # Created by a concurrent request; read it back below.
        pass
    rows = db.table("tags").select("id").eq("name", name).limit(1).execute().data or []
    if not rows:
        raise RuntimeError(f"Could not create tag {name!r}")
    return rows[0]["id"]


@router.get("/{product_id}/tag-suggestions", response_model=TagSuggestionsResponse)
async def get_tag_suggestions(product_id: str, db=Depends(get_db)):
    """Tags suggested for a product from its name and description.

    Public and read-only. Leaves out tags the product has and tags someone has
    already accepted or rejected for it. A banned product gets no suggestions.
    """
    product = _load_product(db, product_id)
    if product.get("banned"):
        return {"product_id": product["id"], "suggestions": []}
    try:
        suggestions = _current_suggestions(db, product)
    except Exception as e:
        raise server_error("Failed to load tag suggestions", e)
    return {"product_id": product["id"], "suggestions": [s.as_dict() for s in suggestions]}


@router.post("/{product_id}/tag-suggestions/review", response_model=TagSuggestionReviewResponse)
@limiter.limit("60/minute")
async def review_tag_suggestion(
    request: Request,
    product_id: str,
    review: TagSuggestionReviewCreate,
    current_user: dict = Depends(get_current_user),
    db=Depends(get_db),
):
    """Accept or reject a suggested tag. Anyone signed in may review.

    Accepting adds the tag to the product. Either way the decision is recorded
    and the tag isn't suggested for this product again.

    - 404: product not found
    - 403: product is banned
    - 409: the tag isn't suggested for this product any more (the product
      changed, or someone reviewed it first)
    """
    product = _load_product(db, product_id)
    if product.get("banned"):
        raise HTTPException(status_code=403, detail="Product is banned and cannot be edited")

    try:
        suggestions = _current_suggestions(db, product)
    except Exception as e:
        raise server_error("Failed to load tag suggestions", e)
    suggestion = next((s for s in suggestions if tag_key(s.tag) == tag_key(review.tag)), None)
    if suggestion is None:
        raise HTTPException(
            status_code=409,
            detail="This tag isn't suggested for this product any more. Reload to see the current suggestions.",
        )

    record = {
        "product_id": product["id"],
        "tag_name": suggestion.tag,
        "decision": review.decision,
        "method": METHOD,
        "field": suggestion.field,
        "matched_text": suggestion.matched_text,
        "reviewed_by": current_user["id"],
        "reviewed_at": datetime.now(UTC).isoformat(),
    }
    try:
        inserted = db.table(REVIEWS_TABLE).insert(record).execute().data or []
    except Exception as e:
        # The unique (product_id, tag_name) constraint: someone reviewed it first.
        logger.info(
            f"[TagSuggestions] Review insert refused for {product['id']}/{suggestion.tag}: {e}"
        )
        raise HTTPException(
            status_code=409,
            detail="Someone already reviewed this suggestion. Reload to see the current suggestions.",
        )

    if review.decision == "accepted":
        try:
            tag_id = _tag_id_for(db, suggestion.tag)
            already = (
                db.table("product_tags")
                .select("id")
                .eq("product_id", product["id"])
                .eq("tag_id", tag_id)
                .execute()
                .data
            )
            if not already:
                db.table("product_tags").insert(
                    {"product_id": product["id"], "tag_id": tag_id}
                ).execute()
        except Exception as e:
            # Undo the decision so the suggestion can be reviewed again.
            if inserted and inserted[0].get("id"):
                try:
                    db.table(REVIEWS_TABLE).delete().eq("id", inserted[0]["id"]).execute()
                except Exception as undo_error:
                    logger.error(
                        f"[TagSuggestions] Could not undo review {inserted[0]['id']}: {undo_error}"
                    )
            raise server_error("Failed to add the tag", e)

    tags = [row["name"] for row in _product_tags(db, product["id"])]
    return {
        "product_id": product["id"],
        "tag": suggestion.tag,
        "decision": review.decision,
        "tags": tags,
    }
