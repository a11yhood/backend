"""Test product endpoints using the Supabase test database"""

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest

pytestmark = pytest.mark.integration


def _slugify_for_test(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "product"


def _normalize_product_row(row: dict) -> dict:
    normalized = dict(row)
    pid = str(normalized.get("id") or uuid.uuid4())
    normalized["id"] = pid

    # Keep test data aligned with current DB constraints.
    if not normalized.get("slug"):
        base = str(normalized.get("name") or pid)
        normalized["slug"] = f"{_slugify_for_test(base)}-{pid[:8]}"

    for dt_field in ("created_at", "updated_at", "source_last_updated"):
        if isinstance(normalized.get(dt_field), datetime):
            normalized[dt_field] = normalized[dt_field].isoformat()

    return normalized


def _insert_products(clean_database, rows: list[dict]):
    payload = [_normalize_product_row(r) for r in rows]
    return clean_database.table("products").insert(payload).execute()


def test_get_products_success(client, test_product):
    response = client.get("/api/products")
    assert response.status_code == 200
    data = response.json()
    assert any(item["id"] == test_product["id"] for item in data)


def test_count_products_success(client, test_product):
    """Test /count endpoint returns total product count"""
    response = client.get("/api/products/count")
    assert response.status_code == 200
    data = response.json()
    assert "count" in data
    assert data["count"] >= 1  # At least the test_product


def test_count_products_with_filters(client, clean_database, test_product):
    """Test /count respects same filters as /products"""
    p1_id = str(uuid.uuid4())
    p2_id = str(uuid.uuid4())
    p3_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": p1_id,
                "name": "Assistive Spoon",
                "description": "Thingiverse fabrication tool",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:spoon",
            },
            {
                "id": p2_id,
                "name": "Voice Control Tool",
                "description": "Github software tool",
                "source": "Github",
                "source_url": "https://github.com/example/tool",
            },
            {
                "id": p3_id,
                "name": "Knit Pattern",
                "description": "Ravelry knit",
                "source": "Ravelry",
                "source_url": "https://www.ravelry.com/patterns/library/knit",
            },
        ],
    )

    # Count all products with Thingiverse or Github source
    response = client.get("/api/products/count?sources=Thingiverse,Github")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 2  # p1 and p2 only


def test_count_products_with_tag_filter(client, clean_database):
    """Test /count filters by tags"""
    tag_id = str(uuid.uuid4())
    p1_id = str(uuid.uuid4())
    p2_id = str(uuid.uuid4())

    clean_database.table("tags").insert({"id": tag_id, "name": "AssistiveTech"}).execute()
    _insert_products(
        clean_database,
        [
            {
                "id": p1_id,
                "name": "Tagged Product",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:tagged",
            },
            {
                "id": p2_id,
                "name": "Untagged Product",
                "source": "Github",
                "source_url": "https://github.com/example/untagged",
            },
        ],
    )
    clean_database.table("product_tags").insert(
        {
            "product_id": p1_id,
            "tag_id": tag_id,
        }
    ).execute()

    response = client.get("/api/products/count?tags=AssistiveTech")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 1  # Only p1


def test_count_products_with_search(client, clean_database):
    """Test /count filters by search term"""
    p1_id = str(uuid.uuid4())
    p2_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": p1_id,
                "name": "Voice Control Software",
                "source": "Github",
                "source_url": "https://github.com/example/voice",
            },
            {
                "id": p2_id,
                "name": "3D Printed Cup",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:cup",
            },
        ],
    )

    response = client.get("/api/products/count?search=voice")
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 1  # Only p1 matches "voice"


def test_count_products_with_search_matches_description_and_tags(client, clean_database):
    description_id = str(uuid.uuid4())
    tagged_id = str(uuid.uuid4())
    other_id = str(uuid.uuid4())
    tag_id = str(uuid.uuid4())

    clean_database.table("tags").insert({"id": tag_id, "name": "Mobility"}).execute()
    _insert_products(
        clean_database,
        [
            {
                "id": description_id,
                "name": "Plain Product",
                "description": "Improves wheelchair comfort",
                "source": "Github",
                "source_url": "https://github.com/example/plain",
            },
            {
                "id": tagged_id,
                "name": "Tagged Product",
                "description": "No direct text hit",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:mobility",
            },
            {
                "id": other_id,
                "name": "Unrelated Product",
                "description": "No match here",
                "source": "Ravelry",
                "source_url": "https://www.ravelry.com/patterns/library/unrelated",
            },
        ],
    )
    clean_database.table("product_tags").insert(
        {
            "product_id": tagged_id,
            "tag_id": tag_id,
        }
    ).execute()

    response = client.get("/api/products/count?search=wheelchair")
    assert response.status_code == 200
    assert response.json()["count"] == 1

    response = client.get("/api/products/count?search=mobility")
    assert response.status_code == 200
    assert response.json()["count"] == 1


def test_get_products_with_filters(client, clean_database, test_product):
    p1_id = str(uuid.uuid4())
    p2_id = str(uuid.uuid4())
    p3_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": p1_id,
                "name": "Assistive Spoon",
                "description": "Thingiverse fabrication tool",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:spoon",
            },
            {
                "id": p2_id,
                "name": "Voice Control Tool",
                "description": "Github software tool",
                "source": "Github",
                "source_url": "https://github.com/example/tool",
            },
            {
                "id": p3_id,
                "name": "Knit Pattern",
                "description": "Ravelry knit",
                "source": "Ravelry",
                "source_url": "https://www.ravelry.com/patterns/library/knit",
            },
        ],
    )

    response = client.get("/api/products?sources=Thingiverse")
    assert response.status_code == 200
    data = response.json()
    ids = {item["id"] for item in data}
    assert p1_id in ids
    assert p2_id not in ids
    assert p3_id not in ids


def test_get_product_by_id(client, test_product):
    response = client.get(f"/api/products/{test_product['id']}")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == test_product["id"]


def test_get_product_by_slug(client, test_product):
    """GET /api/products/{identifier} is a read; it accepts a slug too."""
    response = client.get(f"/api/products/{test_product['slug']}")
    assert response.status_code == 200
    data = response.json()
    assert data["id"] == test_product["id"]


def test_get_products_filtered_by_tags(client, clean_database):
    tag_id = str(uuid.uuid4())
    product_id = str(uuid.uuid4())
    other_product_id = str(uuid.uuid4())

    clean_database.table("tags").insert({"id": tag_id, "name": "AssistiveTech"}).execute()
    _insert_products(
        clean_database,
        [
            {
                "id": product_id,
                "name": "Adapted Cup",
                "description": "Assistive device",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:cup",
            },
            {
                "id": other_product_id,
                "name": "Unrelated Tool",
                "description": "No tag match",
                "source": "Github",
                "source_url": "https://github.com/example/unrelated",
            },
        ],
    )
    clean_database.table("product_tags").insert(
        {
            "product_id": product_id,
            "tag_id": tag_id,
        }
    ).execute()

    resp = client.get("/api/products?tags=AssistiveTech")
    assert resp.status_code == 200
    data = resp.json()
    ids = {item["id"] for item in data}
    assert product_id in ids
    assert other_product_id not in ids


def test_get_products_search_matches_description_and_tags(client, clean_database):
    description_id = str(uuid.uuid4())
    tagged_id = str(uuid.uuid4())
    other_id = str(uuid.uuid4())
    tag_id = str(uuid.uuid4())

    clean_database.table("tags").insert({"id": tag_id, "name": "Mobility"}).execute()
    _insert_products(
        clean_database,
        [
            {
                "id": description_id,
                "name": "Plain Product",
                "description": "Improves wheelchair comfort",
                "source": "Github",
                "source_url": "https://github.com/example/plain-search",
            },
            {
                "id": tagged_id,
                "name": "Tagged Product",
                "description": "No direct text hit",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:mobility-search",
            },
            {
                "id": other_id,
                "name": "Unrelated Product",
                "description": "No match here",
                "source": "Ravelry",
                "source_url": "https://www.ravelry.com/patterns/library/unrelated-search",
            },
        ],
    )
    clean_database.table("product_tags").insert(
        {
            "product_id": tagged_id,
            "tag_id": tag_id,
        }
    ).execute()

    response = client.get("/api/products?search=wheelchair")
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()}
    assert description_id in ids
    assert tagged_id not in ids

    response = client.get("/api/products?search=mobility")
    assert response.status_code == 200
    ids = {item["id"] for item in response.json()}
    assert tagged_id in ids
    assert other_id not in ids


def test_get_products_supports_multiple_source_params(client, clean_database):
    p1_id = str(uuid.uuid4())
    p2_id = str(uuid.uuid4())
    p3_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": p1_id,
                "name": "MultiSource Thingiverse",
                "description": "MultiSource filter",
                "source": "Thingiverse",
                "source_url": "https://www.thingiverse.com/thing:multisource1",
            },
            {
                "id": p2_id,
                "name": "MultiSource Github",
                "description": "MultiSource filter",
                "source": "Github",
                "source_url": "https://github.com/example/multisource2",
            },
            {
                "id": p3_id,
                "name": "MultiSource Other",
                "description": "MultiSource filter",
                "source": "Ravelry",
                "source_url": "https://www.ravelry.com/patterns/library/multisource3",
            },
        ],
    )

    resp = client.get("/api/products?source=Thingiverse&source=Github&search=MultiSource")
    assert resp.status_code == 200
    ids = {item["id"] for item in resp.json()}
    assert p1_id in ids
    assert p2_id in ids
    assert p3_id not in ids


def test_get_products_and_count_filter_by_editor_id(client, clean_database, test_user, test_user_2):
    editor_product_id = str(uuid.uuid4())
    other_product_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": editor_product_id,
                "name": "Editor Scoped Product",
                "description": "Visible to selected editor",
                "source": "Github",
                "source_url": "https://github.com/example/editor-scoped",
                "created_by": test_user["id"],
            },
            {
                "id": other_product_id,
                "name": "Other Product",
                "description": "Not visible to selected editor",
                "source": "Github",
                "source_url": "https://github.com/example/not-editor-scoped",
                "created_by": test_user["id"],
            },
        ],
    )
    clean_database.table("product_editors").insert(
        {"id": str(uuid.uuid4()), "product_id": editor_product_id, "user_id": test_user_2["id"]}
    ).execute()

    resp = client.get(f"/api/products?editor_id={test_user_2['id']}")
    assert resp.status_code == 200
    ids = {item["id"] for item in resp.json()}
    assert editor_product_id in ids
    assert other_product_id not in ids

    count_resp = client.get(f"/api/products/count?editor_id={test_user_2['id']}")
    assert count_resp.status_code == 200
    assert count_resp.json()["count"] == 1


def test_get_products_filters_by_min_display_rating(client, clean_database, test_user):
    high_id = str(uuid.uuid4())
    mixed_id = str(uuid.uuid4())
    user_only_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": high_id,
                "name": "RatingCase High",
                "description": "RatingCase",
                "source": "Github",
                "source_rating": 4.5,
                "computed_rating": 4.5,  # Set computed_rating for test
                "source_url": "https://github.com/example/rating-high",
                "created_by": test_user["id"],
            },
            {
                "id": mixed_id,
                "name": "RatingCase Mixed",
                "description": "RatingCase",
                "source": "Github",
                "source_rating": 2.0,
                "computed_rating": 2.0,  # Will be updated after ratings inserted
                "source_url": "https://github.com/example/rating-mixed",
                "created_by": test_user["id"],
            },
            {
                "id": user_only_id,
                "name": "RatingCase User",
                "description": "RatingCase",
                "source": "Github",
                "source_url": "https://github.com/example/rating-user",
                "created_by": test_user["id"],
            },
        ],
    )

    clean_database.table("ratings").insert(
        [
            {"product_id": mixed_id, "user_id": test_user["id"], "rating": 4},
            {"product_id": user_only_id, "user_id": test_user["id"], "rating": 5},
        ]
    ).execute()
    # Set computed ratings explicitly so this test is deterministic regardless of trigger state.
    clean_database.table("products").update({"computed_rating": 4.5}).eq("id", high_id).execute()
    clean_database.table("products").update({"computed_rating": 3.0}).eq("id", mixed_id).execute()
    clean_database.table("products").update({"computed_rating": 5.0}).eq("id", user_only_id).execute()

    resp = client.get("/api/products?search=RatingCase&min_rating=3.5")
    assert resp.status_code == 200
    data = resp.json()
    ids = {item["id"] for item in data}
    assert high_id in ids  # source_rating=4.5 >= 3.5
    assert mixed_id not in ids  # computed_rating=3.0 < 3.5
    assert user_only_id in ids  # computed_rating=5.0 >= 3.5
    for item in data:
        assert item.get("display_rating") is not None


def test_get_products_filters_by_max_age(client, clean_database, test_user):
    """Test max_age filter shows only recently updated products from source"""
    # Clear all existing products first
    clean_database.table("products").delete().neq(
        "id", "00000000-0000-0000-0000-000000000000"
    ).execute()

    old_id = str(uuid.uuid4())
    recent_id = str(uuid.uuid4())

    # Create old product (last updated from source 10 days ago)
    old_time = datetime.now(UTC) - timedelta(days=10)
    _insert_products(
        clean_database,
        [
            {
                "id": old_id,
                "name": "Old Product",
                "description": "Product updated 10 days ago",
                "source": "Github",
                "source_url": "https://github.com/example/old",
                "created_by": test_user["id"],
                "source_last_updated": old_time,
            },
        ],
    )

    # Create recent product (last updated from source 2 days ago)
    recent_time = datetime.now(UTC) - timedelta(days=2)
    _insert_products(
        clean_database,
        [
            {
                "id": recent_id,
                "name": "Recent Product",
                "description": "Product updated 2 days ago",
                "source": "Github",
                "source_url": "https://github.com/example/recent",
                "created_by": test_user["id"],
                "source_last_updated": recent_time,
            },
        ],
    )

    # Filter for products updated in last 5 days
    resp = client.get("/api/products?max_age=5")
    assert resp.status_code == 200
    data = resp.json()
    ids = {item["id"] for item in data}
    assert recent_id in ids
    assert old_id not in ids

    # Filter for products updated in last 15 days (should include both)
    resp = client.get("/api/products?max_age=15")
    assert resp.status_code == 200
    data = resp.json()
    ids = {item["id"] for item in data}
    assert recent_id in ids
    assert old_id in ids


def test_count_products_respects_max_age(client, clean_database, test_user):
    """Test /count respects max_age filter"""
    # Clear all existing products first
    clean_database.table("products").delete().neq(
        "id", "00000000-0000-0000-0000-000000000000"
    ).execute()

    old_id = str(uuid.uuid4())
    recent_id = str(uuid.uuid4())

    old_time = datetime.now(UTC) - timedelta(days=10)
    recent_time = datetime.now(UTC) - timedelta(days=2)

    _insert_products(
        clean_database,
        [
            {
                "id": old_id,
                "name": "Old Product",
                "source": "Github",
                "source_url": "https://github.com/example/old-count",
                "created_by": test_user["id"],
                "source_last_updated": old_time,
            },
            {
                "id": recent_id,
                "name": "Recent Product",
                "source": "Github",
                "source_url": "https://github.com/example/recent-count",
                "created_by": test_user["id"],
                "source_last_updated": recent_time,
            },
        ],
    )

    # Count with 5 day filter should only include recent
    resp = client.get("/api/products/count?max_age=5")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 1

    # Count with 15 day filter should include both
    resp = client.get("/api/products/count?max_age=15")
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 2


def test_count_products_respects_min_rating(client, clean_database, test_user):
    high_id = str(uuid.uuid4())
    low_id = str(uuid.uuid4())
    user_high_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": high_id,
                "name": "RatingCount High",
                "description": "RatingCount",
                "source": "Github",
                "source_rating": 4.2,
                "computed_rating": 4.2,  # Set computed_rating for test (no trigger in SQLite)
                "source_url": "https://github.com/example/rating-count-high",
                "created_by": test_user["id"],
            },
            {
                "id": low_id,
                "name": "RatingCount Low",
                "description": "RatingCount",
                "source": "Github",
                "source_rating": 3.0,
                "computed_rating": 3.0,  # Set computed_rating for test (no trigger in SQLite)
                "source_url": "https://github.com/example/rating-count-low",
                "created_by": test_user["id"],
            },
            {
                "id": user_high_id,
                "name": "RatingCount User High",
                "description": "RatingCount",
                "source": "Github",
                "source_url": "https://github.com/example/rating-count-user",
                "created_by": test_user["id"],
            },
        ],
    )

    clean_database.table("ratings").insert(
        [
            {"product_id": low_id, "user_id": test_user["id"], "rating": 3},
            {"product_id": user_high_id, "user_id": test_user["id"], "rating": 4},
        ]
    ).execute()

    # Manually update computed_rating since SQLite doesn't have the trigger
    clean_database.table("products").update({"computed_rating": 4.2}).eq("id", high_id).execute()
    clean_database.table("products").update({"computed_rating": 3.0}).eq("id", low_id).execute()
    clean_database.table("products").update({"computed_rating": 4.0}).eq(
        "id", user_high_id
    ).execute()

    resp = client.get("/api/products/count?search=RatingCount&min_rating=4")
    assert resp.status_code == 200
    assert resp.json()["count"] == 2


def test_products_pagination_with_filters(client, clean_database, test_user):
    base_time = datetime.now(UTC).replace(tzinfo=None)
    items = []
    for idx in range(4):
        pid = str(uuid.uuid4())
        created_at = base_time + timedelta(minutes=idx)
        items.append(
            {
                "id": pid,
                "name": f"PageTest {idx}",
                "description": "Pagination check",
                "source": "Github",
                "source_url": f"https://github.com/example/pagetest-{idx}",
                "created_by": test_user["id"],
                "created_at": created_at,
            }
        )
    _insert_products(clean_database, items)

    resp_page = client.get("/api/products?source=Github&search=PageTest&limit=2&offset=1")
    assert resp_page.status_code == 200
    data = resp_page.json()
    assert len(data) == 2

    expected_order = sorted(items, key=lambda p: p["created_at"], reverse=True)
    expected_slice = expected_order[1:3]
    returned_ids = [p["id"] for p in data]
    assert returned_ids == [p["id"] for p in expected_slice]


def test_sort_by_rating_uses_recency_as_secondary_sort(client, clean_database, test_user):
    """When sort_by=rating, products with equal ratings should be ordered by created_at desc."""
    base_time = datetime.now(UTC).replace(tzinfo=None)
    older_id = str(uuid.uuid4())
    newer_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": older_id,
                "name": "SortRatingRecency Older",
                "description": "SortRatingRecency",
                "source": "Github",
                "computed_rating": 4.0,
                "source_url": "https://github.com/example/sort-rating-older",
                "created_by": test_user["id"],
                "created_at": base_time,
            },
            {
                "id": newer_id,
                "name": "SortRatingRecency Newer",
                "description": "SortRatingRecency",
                "source": "Github",
                "computed_rating": 4.0,
                "source_url": "https://github.com/example/sort-rating-newer",
                "created_by": test_user["id"],
                "created_at": base_time + timedelta(minutes=5),
            },
        ],
    )

    resp = client.get("/api/products?search=SortRatingRecency&sort_by=rating&sort_order=desc")
    assert resp.status_code == 200
    data = resp.json()
    ids = [p["id"] for p in data]

    assert newer_id in ids
    assert older_id in ids
    # Newer product should appear before older when ratings are equal
    assert ids.index(newer_id) < ids.index(older_id)


@pytest.mark.parametrize("sort_order", ["desc", "asc"])
def test_sort_by_updated_puts_missing_dates_last(client, clean_database, test_user, sort_order):
    """Products with no source update date should sort after dated ones in either direction."""
    base_time = datetime.now(UTC).replace(tzinfo=None)
    dated_id = str(uuid.uuid4())
    undated_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": dated_id,
                "name": "SortUpdatedNulls Dated",
                "description": "SortUpdatedNulls",
                "source": "Github",
                "source_url": "https://github.com/example/sort-updated-dated",
                "source_last_updated": base_time,
                "created_by": test_user["id"],
                "created_at": base_time,
            },
            {
                "id": undated_id,
                "name": "SortUpdatedNulls Undated",
                "description": "SortUpdatedNulls",
                "source": "Github",
                "source_url": "https://github.com/example/sort-updated-undated",
                "source_last_updated": None,
                "created_by": test_user["id"],
                "created_at": base_time,
            },
        ],
    )

    resp = client.get(f"/api/products?search=SortUpdatedNulls&sort_by=updated_at&sort_order={sort_order}")
    assert resp.status_code == 200
    ids = [p["id"] for p in resp.json()]

    assert ids.index(dated_id) < ids.index(undated_id)


def test_get_product_not_found(client):
    response = client.get("/api/products/nonexistent")
    assert response.status_code == 404


def test_create_product_requires_auth(client):
    product_data = {
        "name": "New Product",
        "description": "Description",
        "source": "github",
        "categories": ["assistive-tech"],
        "source_url": "https://example.com/new-product",
    }

    response = client.post("/api/products", json=product_data)
    assert response.status_code == 401


def test_create_product_success(auth_client, test_user):
    product_data = {
        "name": "New Product",
        "description": "Description",
        "source": "github",
        "categories": ["assistive-tech"],
        "source_url": "https://github.com/user/new-product",
    }

    response = auth_client.post("/api/products", json=product_data)
    assert response.status_code == 201
    data = response.json()
    assert data["name"] == "New Product"
    assert data["created_by"] == test_user["id"]
    assert test_user["id"] not in data["editor_ids"]


def test_update_product_owner_only(auth_client, test_product):
    response = auth_client.put(f"/api/products/{test_product['id']}", json={"name": "New Name"})
    assert response.status_code == 200
    assert response.json()["name"] == "New Name"


def test_update_product_by_slug_rejected(auth_client, test_product):
    """PUT /api/products/{id} is a write; it requires the UUID id, not a slug."""
    response = auth_client.put(f"/api/products/{test_product['slug']}", json={"name": "New Name"})
    assert response.status_code == 404


def test_patch_product_by_id(auth_client, test_product):
    response = auth_client.patch(f"/api/products/{test_product['id']}", json={"name": "Patched Name"})
    assert response.status_code == 200
    assert response.json()["name"] == "Patched Name"


def test_patch_product_by_slug_rejected(auth_client, test_product):
    """PATCH /api/products/{id} is a write; it requires the UUID id, not a slug."""
    response = auth_client.patch(f"/api/products/{test_product['slug']}", json={"name": "Patched Name"})
    assert response.status_code == 404


def test_add_product_owner_success(auth_client, test_product, test_user_2):
    response = auth_client.post(
        f"/api/products/{test_product['id']}/owners",
        json={"user_id": test_user_2["id"]},
    )
    assert response.status_code == 200
    data = response.json()
    assert test_user_2["id"] in data["editor_ids"]


def test_add_product_editor_by_slug_rejected(auth_client, test_product, test_user_2):
    """POST /api/products/{id}/editors/{user_id} is a write; it requires the
    product's UUID id, not a slug."""
    response = auth_client.post(
        f"/api/products/{test_product['slug']}/editors/{test_user_2['id']}"
    )
    assert response.status_code == 404


def test_add_product_editor_collection_style_success(auth_client, test_product, test_user_2):
    response = auth_client.post(
        f"/api/products/{test_product['id']}/editors/{test_user_2['id']}"
    )
    assert response.status_code == 200
    data = response.json()
    assert test_user_2["id"] in data["editor_ids"]


def test_existing_editor_cannot_grant_other_editors(
    auth_client, auth_client_2, clean_database, test_product, test_user_2
):
    third_user_id = str(uuid.uuid4())
    clean_database.table("users").insert(
        {
            "id": third_user_id,
            "github_id": f"test-user-{third_user_id[:8]}",
            "username": f"testuser_{third_user_id[:8]}",
            "email": f"{third_user_id[:8]}@example.com",
            "display_name": "Third User",
            "role": "user",
        }
    ).execute()

    owner_add_response = auth_client.post(
        f"/api/products/{test_product['id']}/editors/{test_user_2['id']}"
    )
    assert owner_add_response.status_code == 200

    editor_grant_response = auth_client_2.post(
        f"/api/products/{test_product['id']}/editors/{third_user_id}"
    )
    assert editor_grant_response.status_code == 403
    assert "Only owners, moderators, and admins" in editor_grant_response.json()["detail"]


def test_product_editor_endpoints_do_not_expose_private_user_fields(
    auth_client, test_product, test_user_2
):
    add_response = auth_client.post(
        f"/api/products/{test_product['id']}/owners",
        json={"user_id": test_user_2["id"]},
    )
    assert add_response.status_code == 200

    editors_response = auth_client.get(f"/api/products/{test_product['id']}/editors")
    assert editors_response.status_code == 200
    editors = editors_response.json()
    assert len(editors) >= 1
    assert all("email" not in editor for editor in editors)

    owners_response = auth_client.get(f"/api/products/{test_product['id']}/owners")
    assert owners_response.status_code == 200
    owners = owners_response.json()
    assert len(owners) >= 1
    assert all("email" not in owner for owner in owners)


def test_product_owners_includes_creator_without_explicit_editor_rows(
    auth_client, test_product, test_user
):
    owners_response = auth_client.get(f"/api/products/{test_product['id']}/owners")
    assert owners_response.status_code == 200

    owners = owners_response.json()
    owner_ids = [owner["id"] for owner in owners]

    assert test_user["id"] in owner_ids
    assert all("email" not in owner for owner in owners)


def test_add_product_owner_forbidden_for_non_editor(auth_client_2, test_product, test_user):
    response = auth_client_2.post(
        f"/api/products/{test_product['id']}/owners",
        json={"user_id": test_user["id"]},
    )
    assert response.status_code == 403


def test_remove_product_owner_success(auth_client, test_product, test_user_2):
    add_response = auth_client.post(
        f"/api/products/{test_product['id']}/owners",
        json={"user_id": test_user_2["id"]},
    )
    assert add_response.status_code == 200

    remove_response = auth_client.delete(
        f"/api/products/{test_product['id']}/owners/{test_user_2['id']}"
    )
    assert remove_response.status_code == 200
    data = remove_response.json()
    assert test_user_2["id"] not in data["editor_ids"]


def test_remove_product_editor_by_slug_rejected(auth_client, test_product, test_user_2):
    """DELETE /api/products/{id}/editors/{user_id} is a write; it requires
    the product's UUID id."""
    add_response = auth_client.post(
        f"/api/products/{test_product['id']}/editors/{test_user_2['id']}"
    )
    assert add_response.status_code == 200

    remove_response = auth_client.delete(
        f"/api/products/{test_product['slug']}/editors/{test_user_2['id']}"
    )
    assert remove_response.status_code == 404

    # The rejected-by-slug delete must not have removed the editor.
    editors_response = auth_client.get(f"/api/products/{test_product['id']}/editors")
    assert editors_response.status_code == 200
    editor_ids = [editor["id"] for editor in editors_response.json()]
    assert test_user_2["id"] in editor_ids


def test_delete_product_owner_success(auth_client, test_product):
    response = auth_client.delete(f"/api/products/{test_product['id']}")
    assert response.status_code == 204


def test_delete_product_by_slug_rejected(auth_client, test_product):
    """DELETE /api/products/{id} is a write; it requires the UUID id, not a slug."""
    response = auth_client.delete(f"/api/products/{test_product['slug']}")
    assert response.status_code == 404


def test_delete_product_non_owner_forbidden(auth_client_2, test_product):
    response = auth_client_2.delete(f"/api/products/{test_product['id']}")
    assert response.status_code == 403
    assert "Not authorized to delete this product" in response.json()["detail"]


def test_delete_product_admin_success(admin_client, test_product):
    response = admin_client.delete(f"/api/products/{test_product['id']}")
    assert response.status_code == 204


def test_bulk_delete_requires_admin(auth_client):
    resp = auth_client.post("/api/products/bulk-delete?source=Github")
    assert resp.status_code == 403


def test_bulk_delete_requires_params(admin_client):
    resp = admin_client.post("/api/products/bulk-delete")
    assert resp.status_code == 400
    assert "Must provide either" in resp.json()["detail"]


def test_bulk_delete_rejects_sources_alias(admin_client):
    resp = admin_client.post("/api/products/bulk-delete?sources=Thingiverse")
    assert resp.status_code == 400
    assert "'sources' is not supported" in resp.json()["detail"]


def test_bulk_delete_rejects_removed_type_filter(admin_client):
    """Types were retired (#270); a stale type filter must not silently widen a delete."""
    for query in ("type=Hardware", "types=Hardware"):
        resp = admin_client.post(f"/api/products/bulk-delete?source=SearchSource&{query}")
        assert resp.status_code == 400
        assert "type filtering has been removed" in resp.json()["detail"]

    resp = admin_client.post(
        "/api/products/bulk-delete", json={"source": ["SearchSource"], "type": ["Hardware"]}
    )
    assert resp.status_code == 400


def test_product_types_endpoint_removed(client):
    resp = client.get("/api/products/types")
    # "types" now falls through to the product-id route and is not a valid product.
    assert resp.status_code in (404, 422)


def test_product_response_omits_type(client, test_product):
    resp = client.get(f"/api/products/{test_product['id']}")
    assert resp.status_code == 200
    assert "type" not in resp.json()


def test_bulk_delete_by_source_query_param(admin_client, clean_database):
    # Insert products under a unique source to isolate the deletion scope
    source_name = "BulkSource"
    p1_id = str(uuid.uuid4())
    p2_id = str(uuid.uuid4())
    keep_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": p1_id,
                "name": "Bulk A",
                "source": source_name,
                "source_url": f"https://example.com/{p1_id}",
            },
            {
                "id": p2_id,
                "name": "Bulk B",
                "source": source_name,
                "source_url": f"https://example.com/{p2_id}",
            },
            {
                "id": keep_id,
                "name": "Keep",
                "source": "Other",
                "source_url": f"https://example.com/{keep_id}",
            },
        ],
    )

    resp = admin_client.post(f"/api/products/bulk-delete?source={source_name}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["deleted_count"] == 2

    remaining_bulk = (
        clean_database.table("products").select("id").eq("source", source_name).execute()
    )
    assert remaining_bulk.data == []

    keep_row = clean_database.table("products").select("id").eq("id", keep_id).execute()
    assert keep_row.data != []


def test_bulk_delete_accepts_json_body(admin_client, clean_database):
    source_name = "JsonSource"
    ids = [str(uuid.uuid4()) for _ in range(2)]
    _insert_products(
        clean_database,
        [
            {
                "id": ids[0],
                "name": "JSON A",
                "source": source_name,
                "source_url": f"https://example.com/{ids[0]}",
            },
            {
                "id": ids[1],
                "name": "JSON B",
                "source": source_name,
                "source_url": f"https://example.com/{ids[1]}",
            },
        ],
    )

    resp = admin_client.post("/api/products/bulk-delete", json={"source": source_name})
    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 2


def test_bulk_delete_by_product_ids_dedupes(admin_client, clean_database):
    ids = [str(uuid.uuid4()) for _ in range(3)]
    for pid in ids:
        _insert_products(
            clean_database,
            [
                {
                    "id": pid,
                    "name": f"Target {pid[:8]}",
                    "source": "DedupSource",
                    "source_url": f"https://example.com/{pid}",
                }
            ],
        )

    resp = admin_client.post(
        "/api/products/bulk-delete",
        json={"product_ids": [ids[0], ids[1], ids[1]]},
    )

    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 2  # duplicate ID should not double count

    remaining = clean_database.table("products").select("id").in_("id", ids).execute()
    remaining_ids = {row["id"] for row in (remaining.data or [])}
    assert remaining_ids == {ids[2]}  # Only the untouched ID should remain


def test_bulk_delete_uses_search_filters(admin_client, clean_database):
    source_name = "SearchSource"
    matching_ids = [str(uuid.uuid4()) for _ in range(2)]
    keep_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": matching_ids[0],
                "name": "Alpha Screen Reader",
                "source": source_name,
                "source_url": f"https://example.com/{matching_ids[0]}",
            },
            {
                "id": matching_ids[1],
                "name": "Alpha Magnifier",
                "source": source_name,
                "source_url": f"https://example.com/{matching_ids[1]}",
            },
            {
                "id": keep_id,
                "name": "Beta Keyboard",
                "source": source_name,
                "source_url": f"https://example.com/{keep_id}",
            },
        ],
    )

    resp = admin_client.post(
        "/api/products/bulk-delete?source=SearchSource&search=Alpha"
    )

    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 2

    remaining = (
        clean_database.table("products").select("id").in_("id", matching_ids + [keep_id]).execute()
    )
    remaining_ids = {row["id"] for row in (remaining.data or [])}
    assert remaining_ids == {keep_id}


def test_bulk_delete_accepts_search_filters_in_json_body(admin_client, clean_database):
    source_name = "Github"
    delete_id = str(uuid.uuid4())
    keep_id = str(uuid.uuid4())

    _insert_products(
        clean_database,
        [
            {
                "id": delete_id,
                "name": "Body Filter Match",
                "source": source_name,
                "source_rating": 4.5,
                "computed_rating": 4.5,
                "source_url": f"https://example.com/{delete_id}",
            },
            {
                "id": keep_id,
                "name": "Body Filter Keep",
                "source": source_name,
                "source_rating": 2.0,
                "computed_rating": 2.0,
                "source_url": f"https://example.com/{keep_id}",
            },
        ],
    )

    clean_database.table("products").update({"computed_rating": 4.5}).eq("id", delete_id).execute()
    clean_database.table("products").update({"computed_rating": 2.0}).eq("id", keep_id).execute()

    resp = admin_client.post(
        "/api/products/bulk-delete",
        json={"source": source_name, "search": "Body Filter", "min_rating": 4.0},
    )

    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 1

    remaining = (
        clean_database.table("products").select("id").in_("id", [delete_id, keep_id]).execute()
    )
    remaining_ids = {row["id"] for row in (remaining.data or [])}
    assert remaining_ids == {keep_id}


def test_bulk_delete_user_submitted_source_leaves_other_sources(admin_client, clean_database):
    """The admin UI's "User-Submitted -> Delete All" must only delete that source.

    The frontend sends source=User-Submitted. The endpoint canonicalizes it against
    supported_sources, so insert rows with whatever value it will actually search for.
    """
    from services.product_queries import canonicalize_sources

    user_source = canonicalize_sources(clean_database, ["User-Submitted"])[0]
    mine_ids = [str(uuid.uuid4()) for _ in range(2)]
    other_ids = [str(uuid.uuid4()) for _ in range(2)]

    _insert_products(
        clean_database,
        [
            {
                "id": pid,
                "name": f"Submitted {i}",
                "source": user_source,
                "source_url": f"https://example.com/{pid}",
                "created_by": None,
            }
            for i, pid in enumerate(mine_ids)
        ]
        + [
            {
                "id": pid,
                "name": f"Scraped {i}",
                "source": source,
                "source_url": f"https://example.com/{pid}",
            }
            for i, (pid, source) in enumerate(zip(other_ids, ["Github", "OtherSource"], strict=True))
        ],
    )

    resp = admin_client.post("/api/products/bulk-delete?source=User-Submitted")
    assert resp.status_code == 200

    rows = (
        clean_database.table("products").select("id").in_("id", mine_ids + other_ids).execute()
    )
    assert {row["id"] for row in (rows.data or [])} == set(other_ids)


def test_bulk_delete_skips_banned_products_unless_include_banned(admin_client, clean_database):
    """Banned products are excluded from a source bulk delete by default.

    The admin product list shows banned products, so a "delete everything from this
    source" action has to pass include_banned=true to remove them too.
    """
    source_name = "BannedBulkSource"
    live_id = str(uuid.uuid4())
    banned_id = str(uuid.uuid4())
    _insert_products(
        clean_database,
        [
            {
                "id": live_id,
                "name": "Live",
                "source": source_name,
                "source_url": f"https://example.com/{live_id}",
            },
            {
                "id": banned_id,
                "name": "Banned",
                "source": source_name,
                "source_url": f"https://example.com/{banned_id}",
                "banned": True,
            },
        ],
    )

    resp = admin_client.post(f"/api/products/bulk-delete?source={source_name}")
    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 1
    remaining = clean_database.table("products").select("id").eq("source", source_name).execute()
    assert {row["id"] for row in (remaining.data or [])} == {banned_id}

    resp = admin_client.post(f"/api/products/bulk-delete?source={source_name}&include_banned=true")
    assert resp.status_code == 200
    assert resp.json()["deleted_count"] == 1
    remaining = clean_database.table("products").select("id").eq("source", source_name).execute()
    assert remaining.data == []


def test_bulk_delete_include_banned_requires_admin(auth_client):
    resp = auth_client.post("/api/products/bulk-delete?source=Github&include_banned=true")
    assert resp.status_code == 403


# ============================================================================
# TESTS FOR STORY 3.1 & 3.4: PRODUCT SUBMISSION WITH URL CHECK
# ============================================================================


def test_product_exists_endpoint_returns_false_for_new_url(client):
    """Test that /exists endpoint returns false for non-existent product"""
    response = client.get("/api/products/exists?source_url=https://example.com/never-submitted")
    assert response.status_code == 200
    data = response.json()
    assert data["exists"] is False
    assert "product" not in data or data.get("product") is None


def test_product_exists_endpoint_returns_product(client, test_product):
    """Test that /exists endpoint returns existing product"""
    response = client.get(f"/api/products/exists?source_url={test_product['source_url']}")
    assert response.status_code == 200
    data = response.json()
    assert data["exists"] is True
    assert data["product"]["id"] == test_product["id"]
    assert data["product"]["name"] == test_product["name"]


# ============================================================================
# BAN / UNBAN
# ============================================================================


def test_admin_can_ban_and_unban_product(admin_client, clean_database, test_product):
    resp = admin_client.post(f"/api/products/{test_product['id']}/ban", json={"reason": "spam"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["banned"] is True
    assert data["banned_reason"] == "spam"

    resp_unban = admin_client.post(f"/api/products/{test_product['id']}/unban")
    assert resp_unban.status_code == 200
    assert resp_unban.json()["banned"] is False


def test_ban_requires_moderator_or_admin(auth_client, test_product):
    resp = auth_client.post(f"/api/products/{test_product['id']}/ban", json={"reason": "spam"})
    assert resp.status_code == 403


def test_include_banned_requires_privileged_role(client, auth_client, clean_database):
    # Seed banned product
    banned_id = str(uuid.uuid4())
    _insert_products(
        clean_database,
        [
            {
                "id": banned_id,
                "name": "Banned Item",
                "description": "",
                "source": "github",
                "banned": True,
            }
        ],
    )

    # Anonymous/user without role cannot request include_banned=true
    resp = client.get("/api/products?include_banned=true")
    assert resp.status_code == 403

    # Regular auth user also forbidden
    resp_auth = auth_client.get("/api/products?include_banned=true")
    assert resp_auth.status_code == 403


def test_banned_products_hidden_from_default_list(client, clean_database, test_product):
    clean_database.table("products").update({"banned": True}).eq("id", test_product["id"]).execute()
    resp = client.get("/api/products")
    assert resp.status_code == 200
    ids = [p["id"] for p in resp.json()]
    assert test_product["id"] not in ids


def test_admin_can_include_banned_products_in_list(admin_client, clean_database, test_product):
    clean_database.table("products").update({"banned": True}).eq("id", test_product["id"]).execute()
    resp = admin_client.get("/api/products?include_banned=true")
    assert resp.status_code == 200
    ids = [p["id"] for p in resp.json()]
    assert test_product["id"] in ids


def test_reject_create_when_existing_product_is_banned(auth_client, clean_database, test_product):
    clean_database.table("products").update({"banned": True}).eq("id", test_product["id"]).execute()

    # Use the same source_url from test_product (which should be github.com)
    payload = {
        "name": "Attempted Recreate",
        "description": "Trying to recreate banned product",
        "source": "github",
        "source_url": test_product["source_url"],
    }

    resp = auth_client.post("/api/products", json=payload)
    assert resp.status_code == 403
    assert "banned" in resp.json().get("detail", "").lower()
