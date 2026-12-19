"""
Tests for collection endpoints
Tests use real API calls via FastAPI TestClient, with test database setup via fixtures
"""

import uuid

import pytest

pytestmark = pytest.mark.integration


class TestCreateCollection:
    """Tests for Story 6.1: User Creates a Collection"""

    def test_create_collection_success(self, client, test_user, auth_headers):
        """Test successful collection creation"""
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "My Favorite Products",
                "description": "Products I love",
                "is_public": True,
            },
        )
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == "My Favorite Products"
        assert data["description"] == "Products I love"
        assert data["is_public"] is True
        assert data["user_id"] == test_user["id"]
        assert data["editor_ids"] == []
        assert data["product_ids"] == []
        assert "id" in data
        assert "created_at" in data
        assert "updated_at" in data

    def test_create_collection_required_name(self, client, test_user, auth_headers):
        """Test that collection name is required"""
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "",
                "description": "Products I love",
                "is_public": True,
            },
        )
        # Pydantic schema validation returns 422 for min_length violation
        assert response.status_code == 422

    def test_create_collection_missing_name(self, client, test_user, auth_headers):
        """Test that collection name field is required"""
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "description": "Products I love",
                "is_public": True,
            },
        )
        assert response.status_code == 422  # Validation error

    def test_create_collection_description_too_long(self, client, test_user, auth_headers):
        """Test description max length validation"""
        long_desc = "a" * 1001
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "My Collection",
                "description": long_desc,
                "is_public": True,
            },
        )
        assert response.status_code == 422

    def test_create_collection_default_visibility_public(self, client, test_user, auth_headers):
        """Test that default visibility is public"""
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "My Collection",
            },
        )
        assert response.status_code == 201
        assert response.json()["is_public"] is True

    def test_create_collection_requires_auth(self, client):
        """Test that authentication is required"""
        response = client.post(
            "/api/collections",
            json={
                "name": "My Collection",
                "is_public": True,
            },
        )
        assert response.status_code == 401

    def test_create_collection_private(self, client, test_user, auth_headers):
        """Test creating a private collection"""
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "My Private Collection",
                "is_public": False,
            },
        )
        assert response.status_code == 201
        assert response.json()["is_public"] is False

    def test_create_collection_does_not_add_creator_as_editor(
        self, client, test_user, auth_headers, sqlite_db
    ):
        """Owner identity should not be duplicated in collection_editors."""
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Owned Collection"},
        )
        assert response.status_code == 201
        collection_id = response.json()["id"]

        editors = (
            sqlite_db.table("collection_editors")
            .select("user_id")
            .eq("collection_id", collection_id)
            .execute()
        )
        assert not any(row["user_id"] == test_user["id"] for row in (editors.data or []))

    def test_create_collection_from_search_uses_shared_text_and_tag_search(
        self, client, test_user, auth_headers, clean_database
    ):
        description_id = str(uuid.uuid4())
        tagged_id = str(uuid.uuid4())
        other_id = str(uuid.uuid4())
        tag_id = str(uuid.uuid4())

        clean_database.table("tags").insert({"id": tag_id, "name": "Mobility"}).execute()
        clean_database.table("products").insert(
            [
                {
                    "id": description_id,
                    "name": "Plain Product",
                    "description": "Improves wheelchair comfort",
                    "source": "Github",
                    "slug": f"plain-product-{description_id[:8]}",
                    "source_url": "https://github.com/example/plain-collection-search",
                },
                {
                    "id": tagged_id,
                    "name": "Tagged Product",
                    "description": "No direct text hit",
                    "source": "Thingiverse",
                    "slug": f"tagged-product-{tagged_id[:8]}",
                    "source_url": "https://www.thingiverse.com/thing:mobility-collection-search",
                },
                {
                    "id": other_id,
                    "name": "Unrelated Product",
                    "description": "No match here",
                    "source": "Ravelry",
                    "slug": f"unrelated-product-{other_id[:8]}",
                    "source_url": "https://www.ravelry.com/patterns/library/unrelated-collection-search",
                },
            ]
        ).execute()
        clean_database.table("product_tags").insert(
            {
                "product_id": tagged_id,
                "tag_id": tag_id,
            }
        ).execute()

        response = client.post(
            "/api/collections/from-search",
            headers=auth_headers(test_user),
            json={"name": "Wheelchair Search", "search": "wheelchair"},
        )
        assert response.status_code == 201
        assert response.json()["product_ids"] == [description_id]

        response = client.post(
            "/api/collections/from-search",
            headers=auth_headers(test_user),
            json={"name": "Mobility Search", "search": "mobility"},
        )
        assert response.status_code == 201
        assert response.json()["product_ids"] == [tagged_id]

    def test_create_collection_with_mixed_entries_preserves_order_in_round_trip(
        self, client, test_user, test_product, auth_headers, clean_database
    ):
        nested_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Nested Collection"},
        )
        assert nested_collection.status_code == 201
        nested_collection_id = nested_collection.json()["id"]

        second_product_id = str(uuid.uuid4())
        clean_database.table("products").insert(
            {
                "id": second_product_id,
                "name": "Second Product",
                "description": "Secondary product for mixed entries",
                "source": "Github",
                "slug": f"second-product-{second_product_id[:8]}",
                "source_url": f"https://github.com/example/second-product-{second_product_id[:8]}",
                "created_by": test_user["id"],
            }
        ).execute()

        payload_entries = [
            {"kind": "collection", "collection_id": nested_collection_id},
            {"kind": "product", "product_id": second_product_id},
            {"kind": "query", "query": {"search": "wheelchair", "source": "Github"}},
            {"kind": "product", "product_id": test_product["id"]},
        ]

        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "Mixed Entries Collection",
                "entries": payload_entries,
            },
        )
        assert response.status_code == 201
        created = response.json()
        assert [entry["kind"] for entry in created["entries"]] == [
            "collection",
            "product",
            "query",
            "product",
        ]
        assert created["product_ids"] == [second_product_id, test_product["id"]]

        details = client.get(f"/api/collections/{created['id']}", headers=auth_headers(test_user))
        assert details.status_code == 200
        detailed = details.json()
        assert [entry["kind"] for entry in detailed["entries"]] == [
            "collection",
            "product",
            "query",
            "product",
        ]

    def test_create_collection_cleans_up_row_when_entry_replacement_fails(
        self, client, test_user, auth_headers, monkeypatch, clean_database
    ):
        from routers import collections as collections_router

        def fail_replace(*_args, **_kwargs):
            raise RuntimeError("simulated replacement failure")

        monkeypatch.setattr(collections_router, "_replace_collection_entries", fail_replace)

        product_id = str(uuid.uuid4())
        clean_database.table("products").insert(
            {
                "id": product_id,
                "name": "Cleanup Failure Product",
                "description": "Created to trigger a failed collection replacement",
                "source": "Github",
                "slug": f"cleanup-failure-product-{product_id[:8]}",
                "source_url": f"https://github.com/example/cleanup-{product_id[:8]}",
                "created_by": test_user["id"],
            }
        ).execute()

        unique_name = f"Cleanup Failure {uuid.uuid4().hex[:8]}"
        with pytest.raises(RuntimeError, match="simulated replacement failure"):
            client.post(
                "/api/collections",
                headers=auth_headers(test_user),
                json={
                    "name": unique_name,
                    "entries": [{"kind": "product", "product_id": product_id}],
                },
            )

        collection_rows = (
            clean_database.table("collections")
            .select("id, name")
            .eq("name", unique_name)
            .execute()
        )
        assert collection_rows.data == []

    def test_update_collection_with_mixed_entries_preserves_order(
        self, client, test_user, test_product, auth_headers
    ):
        nested_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Nested For Update"},
        )
        assert nested_collection.status_code == 201
        nested_collection_id = nested_collection.json()["id"]

        base_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Update Mixed Entries"},
        )
        assert base_collection.status_code == 201
        collection_id = base_collection.json()["id"]

        update_response = client.put(
            f"/api/collections/{collection_id}",
            headers=auth_headers(test_user),
            json={
                "entries": [
                    {"kind": "product", "product_id": test_product["id"]},
                    {"kind": "query", "query": {"search": "mobility", "source": "Github"}},
                    {"kind": "collection", "collection_id": nested_collection_id},
                ]
            },
        )
        assert update_response.status_code == 200
        updated = update_response.json()
        assert [entry["kind"] for entry in updated["entries"]] == [
            "product",
            "query",
            "collection",
        ]
        assert updated["product_ids"] == [test_product["id"]]

    def test_create_collection_duplicate_product_entries_rejected(
        self, client, test_user, test_product, auth_headers
    ):
        """Test that creating a collection with duplicate product entries returns 400"""
        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "Dup Products",
                "entries": [
                    {"kind": "product", "product_id": test_product["id"]},
                    {"kind": "product", "product_id": test_product["id"]},
                ],
            },
        )
        assert response.status_code == 400

    def test_create_collection_duplicate_collection_entries_rejected(
        self, client, test_user, auth_headers
    ):
        """Test that creating a collection with duplicate nested-collection entries returns 400"""
        nested = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Nested Dup Target"},
        ).json()

        response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "Dup Collections",
                "entries": [
                    {"kind": "collection", "collection_id": nested["id"]},
                    {"kind": "collection", "collection_id": nested["id"]},
                ],
            },
        )
        assert response.status_code == 400

    def test_update_collection_duplicate_entries_rejected(
        self, client, test_user, test_product, auth_headers
    ):
        """Test that updating a collection with duplicate entries returns 400"""
        collection_id = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Update Dup"},
        ).json()["id"]

        response = client.put(
            f"/api/collections/{collection_id}",
            headers=auth_headers(test_user),
            json={
                "entries": [
                    {"kind": "product", "product_id": test_product["id"]},
                    {"kind": "product", "product_id": test_product["id"]},
                ]
            },
        )
        assert response.status_code == 400


class TestGetUserCollections:
    """Tests for Story 6.2: User Views Their Collections"""

    def test_get_user_collections(self, client, test_user, auth_headers):
        """Test fetching user's collections"""
        # Create a collection
        create_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Collection 1", "is_public": True},
        )
        collection_id = create_response.json()["id"]

        # Get collections
        response = client.get("/api/collections", headers=auth_headers(test_user))
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) >= 1
        assert any(c["id"] == collection_id for c in data)
        assert all(test_user["id"] not in c["editor_ids"] for c in data if c["id"] == collection_id)
        assert all(c["access_role"] == "owner" for c in data if c["id"] == collection_id)
        assert all(c["is_owner"] is True for c in data if c["id"] == collection_id)

    def test_get_user_collections_includes_owned_and_editor_managed(
        self, client, test_user, test_user_2, auth_headers
    ):
        """Test that user sees both owned and editor-managed collections."""
        # Create collection for user 1
        owner_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "User 1 Collection", "is_public": True},
        )
        assert owner_response.status_code == 201
        owner_collection = owner_response.json()

        # Create collection for user 2
        editor_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user_2),
            json={"name": "User 2 Collection", "is_public": True},
        )
        assert editor_response.status_code == 201
        editor_collection = editor_response.json()

        # Grant user 1 editor access to user 2's collection
        add_editor_response = client.post(
            f"/api/collections/{editor_collection['id']}/editors/{test_user['id']}",
            headers=auth_headers(test_user_2),
        )
        assert add_editor_response.status_code == 200

        # User 1 should see both owned and editor-managed collections
        response = client.get("/api/collections", headers=auth_headers(test_user))
        assert response.status_code == 200
        collections = response.json()
        assert len(collections) == 2

        by_id = {collection["id"]: collection for collection in collections}
        assert owner_collection["id"] in by_id
        assert editor_collection["id"] in by_id

        assert by_id[owner_collection["id"]]["access_role"] == "owner"
        assert by_id[owner_collection["id"]]["is_owner"] is True

        assert by_id[editor_collection["id"]]["access_role"] == "editor"
        assert by_id[editor_collection["id"]]["is_owner"] is False

    def test_get_user_collections_empty(self, client, test_user, auth_headers):
        """Test getting collections when user has none"""
        response = client.get("/api/collections", headers=auth_headers(test_user))
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 0

    def test_get_user_collections_requires_auth(self, client):
        """Test that getting collections requires authentication"""
        response = client.get("/api/collections")
        assert response.status_code == 401


class TestCollectionResponseContracts:
    """Contract tests for mixed-entry response consistency across endpoints."""

    @staticmethod
    def _assert_product_entries_match_product_ids(collection: dict) -> None:
        product_entry_ids = [
            entry["product_id"]
            for entry in (collection.get("entries") or [])
            if entry.get("kind") == "product" and entry.get("product_id")
        ]
        assert collection.get("product_ids") == product_entry_ids
        assert len(collection.get("product_slugs") or []) == len(collection.get("product_ids") or [])

    def test_mixed_entry_contract_consistent_across_create_get_and_list(
        self, client, test_user, test_product, auth_headers, clean_database
    ):
        nested = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Contract Nested"},
        )
        assert nested.status_code == 201
        nested_id = nested.json()["id"]

        second_product_id = str(uuid.uuid4())
        clean_database.table("products").insert(
            {
                "id": second_product_id,
                "name": "Contract Product",
                "description": "Second product for contract test",
                "source": "Github",
                "slug": f"contract-product-{second_product_id[:8]}",
                "source_url": f"https://github.com/example/contract-{second_product_id[:8]}",
                "created_by": test_user["id"],
            }
        ).execute()

        entries = [
            {"kind": "collection", "collection_id": nested_id},
            {"kind": "product", "product_id": second_product_id},
            {"kind": "query", "query": {"search": "mobility", "source": "Github"}},
            {"kind": "product", "product_id": test_product["id"]},
        ]

        created_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Contract Mixed Collection", "entries": entries},
        )
        assert created_response.status_code == 201
        created = created_response.json()

        expected_kind_order = ["collection", "product", "query", "product"]
        assert [entry["kind"] for entry in created["entries"]] == expected_kind_order
        self._assert_product_entries_match_product_ids(created)

        detail_response = client.get(
            f"/api/collections/{created['id']}",
            headers=auth_headers(test_user),
        )
        assert detail_response.status_code == 200
        detail = detail_response.json()
        assert [entry["kind"] for entry in detail["entries"]] == expected_kind_order
        self._assert_product_entries_match_product_ids(detail)

        mine_response = client.get("/api/collections", headers=auth_headers(test_user))
        assert mine_response.status_code == 200
        mine = next(item for item in mine_response.json() if item["id"] == created["id"])
        assert [entry["kind"] for entry in mine["entries"]] == expected_kind_order
        self._assert_product_entries_match_product_ids(mine)

        public_response = client.get("/api/collections/public")
        assert public_response.status_code == 200
        public_item = next(item for item in public_response.json() if item["id"] == created["id"])
        assert [entry["kind"] for entry in public_item["entries"]] == expected_kind_order
        self._assert_product_entries_match_product_ids(public_item)

    def test_get_user_collections_preserves_access_markers_with_mixed_entries(
        self, client, test_user, test_user_2, test_product, auth_headers
    ):
        owner_collection_resp = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "Owner Mixed",
                "entries": [{"kind": "product", "product_id": test_product["id"]}],
            },
        )
        assert owner_collection_resp.status_code == 201
        owner_collection = owner_collection_resp.json()

        editor_collection_resp = client.post(
            "/api/collections",
            headers=auth_headers(test_user_2),
            json={
                "name": "Editor Mixed",
                "entries": [
                    {"kind": "query", "query": {"search": "assistive", "source": "Github"}},
                    {"kind": "product", "product_id": test_product["id"]},
                ],
            },
        )
        assert editor_collection_resp.status_code == 201
        editor_collection = editor_collection_resp.json()

        add_editor_response = client.post(
            f"/api/collections/{editor_collection['id']}/editors/{test_user['id']}",
            headers=auth_headers(test_user_2),
        )
        assert add_editor_response.status_code == 200

        response = client.get("/api/collections", headers=auth_headers(test_user))
        assert response.status_code == 200
        by_id = {item["id"]: item for item in response.json()}

        assert by_id[owner_collection["id"]]["access_role"] == "owner"
        assert by_id[owner_collection["id"]]["is_owner"] is True
        self._assert_product_entries_match_product_ids(by_id[owner_collection["id"]])

        assert by_id[editor_collection["id"]]["access_role"] == "editor"
        assert by_id[editor_collection["id"]]["is_owner"] is False
        self._assert_product_entries_match_product_ids(by_id[editor_collection["id"]])

    def test_update_entries_contract_keeps_order_and_product_coherence(
        self, client, test_user, test_product, auth_headers
    ):
        nested = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Nested For Contract Update"},
        )
        assert nested.status_code == 201

        base = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Update Contract Base"},
        )
        assert base.status_code == 201
        collection_id = base.json()["id"]

        updated_response = client.put(
            f"/api/collections/{collection_id}",
            headers=auth_headers(test_user),
            json={
                "entries": [
                    {"kind": "query", "query": {"search": "wheelchair", "source": "Github"}},
                    {"kind": "product", "product_id": test_product["id"]},
                    {"kind": "collection", "collection_id": nested.json()["id"]},
                ]
            },
        )
        assert updated_response.status_code == 200
        updated = updated_response.json()

        assert [entry["kind"] for entry in updated["entries"]] == ["query", "product", "collection"]
        self._assert_product_entries_match_product_ids(updated)


class TestGetPublicCollections:
    """Tests for Story 6.3: Browse Public Collections"""

    def test_get_public_collections(self, client, test_user, auth_headers):
        """Test fetching public collections"""
        # Create public and private collections
        client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Public Collection", "is_public": True},
        )
        client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Private Collection", "is_public": False},
        )

        # Get public collections (no auth needed)
        response = client.get("/api/collections/public")
        assert response.status_code == 200
        data = response.json()
        assert any(c["name"] == "Public Collection" for c in data)
        assert not any(c["name"] == "Private Collection" for c in data)

    def test_public_collections_with_search(self, client, test_user, auth_headers):
        """Test searching public collections"""
        client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Yarn Stash", "is_public": True},
        )
        client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Patterns Library", "is_public": True},
        )
        client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={
                "name": "Hidden Title",
                "description": "Contains a wheelchair-friendly roundup",
                "is_public": True,
            },
        )

        response = client.get("/api/collections/public?search=yarn")
        assert response.status_code == 200
        collections = response.json()
        assert any("yarn" in c["name"].lower() for c in collections)

        description_response = client.get("/api/collections/public?search=wheelchair")
        assert description_response.status_code == 200
        description_collections = description_response.json()
        assert any(
            c["description"] == "Contains a wheelchair-friendly roundup"
            for c in description_collections
        )

    def test_public_collections_with_sort(self, client, test_user, auth_headers):
        """Test sorting public collections"""
        client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "First", "is_public": True},
        )
        client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Second", "is_public": True},
        )

        response = client.get("/api/collections/public?sort_by=created_at")
        assert response.status_code == 200
        assert response.json() is not None

    def test_public_collections_filter_by_editor_id(
        self, client, test_user, test_user_2, auth_headers, sqlite_db
    ):
        owner_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user_2),
            json={"name": "Owned By Editor", "is_public": True},
        )
        editor_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Edited By User 2", "is_public": True},
        )
        unrelated_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Unrelated Public", "is_public": True},
        )

        owner_collection_id = owner_collection.json()["id"]
        editor_collection_id = editor_collection.json()["id"]
        unrelated_collection_id = unrelated_collection.json()["id"]

        sqlite_db.table("collection_editors").insert(
            {
                "id": str(uuid.uuid4()),
                "collection_id": editor_collection_id,
                "user_id": test_user_2["id"],
            }
        ).execute()

        response = client.get(f"/api/collections/public?editor_id={test_user_2['id']}")
        assert response.status_code == 200
        ids = {item["id"] for item in response.json()}
        assert owner_collection_id in ids
        assert editor_collection_id in ids
        assert unrelated_collection_id not in ids


class TestGetCollectionDetails:
    """Tests for Story 6.4: View Collection Details"""

    def test_get_collection_details_public(self, client, test_user, auth_headers):
        """Test getting details of a public collection"""
        # Create public collection
        create_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Public Collection", "description": "A public collection"},
        )
        collection_id = create_response.json()["id"]

        # Get details without auth
        response = client.get(f"/api/collections/{collection_id}")
        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "Public Collection"
        assert data["description"] == "A public collection"
        assert test_user["id"] not in data["editor_ids"]

    def test_get_collection_details_private_owner(self, client, test_user, auth_headers):
        """Test owner can get their private collection"""
        # Create private collection
        create_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Private Collection", "is_public": False},
        )
        collection_id = create_response.json()["id"]

        # Get details as owner
        response = client.get(f"/api/collections/{collection_id}", headers=auth_headers(test_user))
        assert response.status_code == 200
        assert response.json()["name"] == "Private Collection"

    def test_get_collection_details_private_non_owner(
        self, client, test_user, test_user_2, auth_headers
    ):
        """Test non-owner cannot get private collection"""
        # Create private collection as user 1
        create_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Private Collection", "is_public": False},
        )
        collection_id = create_response.json()["id"]

        # Try to access as user 2
        response = client.get(
            f"/api/collections/{collection_id}", headers=auth_headers(test_user_2)
        )
        assert response.status_code == 403

    def test_get_collection_details_not_found(self, client):
        """Test getting non-existent collection"""
        response = client.get(f"/api/collections/{uuid.uuid4()}")
        assert response.status_code == 404

    def test_get_collection_details_private_editor_can_view(
        self, client, test_user, test_user_2, auth_headers, sqlite_db
    ):
        """An editor can view a private collection."""
        create_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Private Collection", "is_public": False},
        )
        collection_id = create_response.json()["id"]

        sqlite_db.table("collection_editors").insert(
            {"collection_id": collection_id, "user_id": test_user_2["id"]}
        ).execute()

        response = client.get(
            f"/api/collections/{collection_id}", headers=auth_headers(test_user_2)
        )
        assert response.status_code == 200

    def test_get_collection_details_includes_product_slugs(self, client, test_user, test_product, auth_headers):
        """Test that get collection by slug/id returns product_slugs (not just product_ids)"""
        # Create a collection and add a product
        create_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Slug Test Collection"}
        )
        assert create_response.status_code == 201
        collection_id = create_response.json()["id"]
        collection_slug = create_response.json()["slug"]

        # Add the test product (write endpoint requires UUID ids, not slugs)
        add_response = client.post(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user)
        )
        assert add_response.status_code == 200

        # Fetch by slug directly (simulates direct URL load) — GET still accepts a slug
        response = client.get(f"/api/collections/{collection_slug}")
        assert response.status_code == 200
        data = response.json()
        assert test_product["id"] in data["product_ids"]
        assert test_product["slug"] in data["product_slugs"]


class TestCollectionUpdateSlugStability:
    """Editing a collection must not rename its slug unless the name changes."""

    def test_resending_unchanged_name_keeps_slug(self, client, test_user, auth_headers):
        created = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Stable Slug Test"}
        ).json()

        response = client.put(
            f"/api/collections/{created['id']}",
            headers=auth_headers(test_user),
            json={"name": "Stable Slug Test", "description": "New description"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["slug"] == created["slug"]
        assert data["description"] == "New description"

    def test_changing_name_still_regenerates_slug(self, client, test_user, auth_headers):
        created = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Old Slug Name"}
        ).json()

        response = client.put(
            f"/api/collections/{created['id']}",
            headers=auth_headers(test_user),
            json={"name": "Brand New Slug Name"},
        )

        assert response.status_code == 200
        assert response.json()["slug"] == "brand-new-slug-name"


class TestCollectionWriteEndpointsRequireUuid:
    """Writes on a collection (or its relationships) require the UUID id, not
    a slug: a collection's slug is regenerated whenever its name changes
    (see update_collection), so a slug can be freed and later reassigned to
    a different collection. Accepting a slug on a write would let a stale
    client silently retarget a renamed collection's old slug at a brand-new,
    unrelated collection. Reads (GET) still accept a slug — see
    test_get_collection_details_includes_product_slugs above.
    """

    def test_update_by_slug_rejected(self, client, test_user, auth_headers):
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Slug Write Test"}
        )
        collection_slug = create_response.json()["slug"]

        response = client.put(
            f"/api/collections/{collection_slug}",
            headers=auth_headers(test_user),
            json={"name": "New Name"},
        )
        assert response.status_code == 404

    def test_delete_by_slug_rejected(self, client, test_user, auth_headers):
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Slug Delete Test"}
        )
        collection_slug = create_response.json()["slug"]

        response = client.delete(
            f"/api/collections/{collection_slug}", headers=auth_headers(test_user)
        )
        assert response.status_code == 404

    def test_add_editor_by_collection_slug_rejected(
        self, client, test_user, test_user_2, auth_headers
    ):
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Slug Editor Test"}
        )
        collection_slug = create_response.json()["slug"]

        response = client.post(
            f"/api/collections/{collection_slug}/editors/{test_user_2['id']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 404

    def test_add_product_by_collection_slug_rejected(
        self, client, test_user, test_product, auth_headers
    ):
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Slug Product Test"}
        )
        collection_slug = create_response.json()["slug"]

        response = client.post(
            f"/api/collections/{collection_slug}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 404

    def test_add_product_by_product_slug_rejected(
        self, client, test_user, test_product, auth_headers
    ):
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Slug Product Test 2"}
        )
        collection_id = create_response.json()["id"]

        response = client.post(
            f"/api/collections/{collection_id}/products/{test_product['slug']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 404

    def test_bulk_add_products_by_slug_rejected(self, client, test_user, test_product, auth_headers):
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Bulk Slug Test"}
        )
        collection_id = create_response.json()["id"]

        response = client.post(
            f"/api/collections/{collection_id}/products",
            headers=auth_headers(test_user),
            json={"product_ids": [test_product["slug"]]},
        )
        assert response.status_code == 404


class TestUpdateCollection:
    """Tests for Story 6.5: Edit Collection"""

    def test_update_collection_success(self, client, test_user, auth_headers):
        """Test successful collection update"""
        # Create collection
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Original Name"}
        )
        collection_id = create_response.json()["id"]

        # Update collection
        response = client.put(
            f"/api/collections/{collection_id}",
            headers=auth_headers(test_user),
            json={"name": "New Name", "description": "New description"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "New Name"
        assert data["description"] == "New description"

    def test_update_collection_requires_ownership(
        self, client, test_user, test_user_2, auth_headers
    ):
        """Test that only owner can update collection"""
        # Create collection as user 1
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Collection"}
        )
        collection_id = create_response.json()["id"]

        # Try to update as user 2
        response = client.put(
            f"/api/collections/{collection_id}",
            headers=auth_headers(test_user_2),
            json={"name": "Hacked"},
        )
        assert response.status_code == 403

    def test_update_collection_allows_editor(
        self, client, test_user, test_user_2, auth_headers, sqlite_db
    ):
        """Test that a collection editor can update collection details."""
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Collection"}
        )
        collection_id = create_response.json()["id"]
        sqlite_db.table("collection_editors").insert(
            {"collection_id": collection_id, "user_id": test_user_2["id"]}
        ).execute()

        response = client.put(
            f"/api/collections/{collection_id}",
            headers=auth_headers(test_user_2),
            json={"name": "Editor Updated"},
        )
        assert response.status_code == 200
        assert response.json()["name"] == "Editor Updated"

    def test_update_collection_visibility(self, client, test_user, auth_headers):
        """Test updating collection visibility"""
        create_response = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Collection", "is_public": True},
        )
        collection_id = create_response.json()["id"]

        response = client.put(
            f"/api/collections/{collection_id}",
            headers=auth_headers(test_user),
            json={"is_public": False},
        )
        assert response.status_code == 200
        assert response.json()["is_public"] is False

    def test_update_collection_requires_auth(self, client):
        """Test that updating collection requires authentication"""
        response = client.put(f"/api/collections/{uuid.uuid4()}", json={"name": "New Name"})
        assert response.status_code == 401


class TestDeleteCollection:
    """Tests for Story 6.6: Delete Collection"""

    def test_delete_collection_success(self, client, test_user, auth_headers):
        """Test successful collection deletion"""
        # Create collection
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "To Delete"}
        )
        collection_id = create_response.json()["id"]

        # Delete it
        response = client.delete(
            f"/api/collections/{collection_id}", headers=auth_headers(test_user)
        )
        assert response.status_code == 204

        # Verify it's gone
        get_response = client.get(
            f"/api/collections/{collection_id}", headers=auth_headers(test_user)
        )
        assert get_response.status_code == 404

    def test_delete_collection_requires_ownership(
        self, client, test_user, test_user_2, auth_headers
    ):
        """Test that only owner can delete collection"""
        # Create collection as user 1
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Collection"}
        )
        collection_id = create_response.json()["id"]

        # Try to delete as user 2
        response = client.delete(
            f"/api/collections/{collection_id}", headers=auth_headers(test_user_2)
        )
        assert response.status_code == 403

    def test_delete_collection_requires_auth(self, client):
        """Test that deleting collection requires authentication"""
        response = client.delete(f"/api/collections/{uuid.uuid4()}")
        assert response.status_code == 401


class TestCollectionEditors:
    """Tests for collection editor management routes."""

    def test_get_collection_editors_public(self, client, test_user, auth_headers):
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Editors Visible"}
        ).json()

        response = client.get(f"/api/collections/{collection['id']}/editors")
        assert response.status_code == 200
        data = response.json()
        assert data["collection_id"] == collection["id"]
        assert test_user["id"] not in data["editor_ids"]

    def test_owner_cannot_be_added_as_editor(self, client, test_user, auth_headers):
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "No Owner Editor"}
        ).json()

        response = client.post(
            f"/api/collections/{collection['id']}/editors/{test_user['id']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 400

    def test_owner_can_add_and_remove_editor(
        self, client, test_user, test_user_2, auth_headers
    ):
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Manage Editors"}
        ).json()

        add_response = client.post(
            f"/api/collections/{collection['id']}/editors/{test_user_2['id']}",
            headers=auth_headers(test_user),
        )
        assert add_response.status_code == 200
        assert test_user_2["id"] in add_response.json()["editor_ids"]

        remove_response = client.delete(
            f"/api/collections/{collection['id']}/editors/{test_user_2['id']}",
            headers=auth_headers(test_user),
        )
        assert remove_response.status_code == 200
        assert test_user_2["id"] not in remove_response.json()["editor_ids"]

    def test_non_owner_cannot_manage_editors(
        self, client, test_user, test_user_2, auth_headers
    ):
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Owner Only"}
        ).json()

        response = client.post(
            f"/api/collections/{collection['id']}/editors/{test_user['id']}",
            headers=auth_headers(test_user_2),
        )
        assert response.status_code == 403

    def test_cannot_remove_owner_from_editors(self, client, test_user, auth_headers):
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Keep Owner"}
        ).json()

        response = client.delete(
            f"/api/collections/{collection['id']}/editors/{test_user['id']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 400

    def test_add_editor_requires_valid_existing_user(self, client, test_user, auth_headers):
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "User Validation"}
        ).json()

        response = client.post(
            f"/api/collections/{collection['id']}/editors/{uuid.uuid4()}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 404


class TestAddProductToCollection:
    """Tests for Story 6.7: Add Products to Collection"""

    def test_add_product_to_collection_success(self, client, test_user, test_product, auth_headers):
        """Test adding a product to collection"""
        # Create collection
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "My Products"}
        )
        collection_id = create_response.json()["id"]

        # Add product
        response = client.post(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 200
        data = response.json()
        assert test_product["id"] in data["product_ids"]

    def test_add_product_nonexistent_collection(
        self, client, test_user, test_product, auth_headers
    ):
        """Test adding product to non-existent collection"""
        response = client.post(
            f"/api/collections/{uuid.uuid4()}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 404

    def test_add_product_requires_ownership(
        self, client, test_user, test_user_2, test_product, auth_headers
    ):
        """Test that only owner can add products"""
        # Create collection as user 1
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "My Products"}
        )
        collection_id = create_response.json()["id"]

        # Try to add product as user 2
        response = client.post(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user_2),
        )
        assert response.status_code == 403

    def test_add_product_allows_editor(
        self, client, test_user, test_user_2, test_product, auth_headers, sqlite_db
    ):
        """Test that an editor can add products."""
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "My Products"}
        )
        collection_id = create_response.json()["id"]
        sqlite_db.table("collection_editors").insert(
            {"collection_id": collection_id, "user_id": test_user_2["id"]}
        ).execute()

        response = client.post(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user_2),
        )
        assert response.status_code == 200
        assert test_product["id"] in response.json()["product_ids"]


class TestRemoveProductFromCollection:
    """Tests for Story 6.8: Remove Products from Collection"""

    def test_remove_product_from_collection_success(
        self, client, test_user, test_product, auth_headers
    ):
        """Test removing a product from collection"""
        # Create collection and add product
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "My Products"}
        )
        collection_id = create_response.json()["id"]

        client.post(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        # Remove product
        response = client.delete(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        assert response.status_code == 200
        data = response.json()
        assert test_product["id"] not in data["product_ids"]

    def test_remove_product_idempotent(self, client, test_user, test_product, auth_headers):
        """Test that removing product twice is idempotent"""
        # Create collection with product
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "My Products"}
        )
        collection_id = create_response.json()["id"]

        client.post(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        # Remove twice
        client.delete(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        response = client.delete(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        assert response.status_code == 200
        data = response.json()
        assert test_product["id"] not in data["product_ids"]

    def test_remove_product_requires_ownership(
        self, client, test_user, test_user_2, test_product, auth_headers
    ):
        """Test that only owner can remove products"""
        # Create collection as user 1
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "My Products"}
        )
        collection_id = create_response.json()["id"]

        # Try to remove as user 2
        response = client.delete(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user_2),
        )
        assert response.status_code == 403


class TestAddMultipleProductsToCollection:
    """Tests for bulk product operations"""

    def test_add_multiple_products_success(
        self, client, test_product, clean_database, test_user, auth_headers
    ):
        """Test adding multiple products at once"""
        # Create another test product
        product_data = {
            "name": "Second Product",
            "description": "Another test product",
            "source": "github",
            "source_url": f"https://github.com/example/second-{uuid.uuid4().hex[:8]}",
            "slug": f"second-product-{uuid.uuid4().hex[:8]}",
            "created_by": test_user["id"],
        }
        result = clean_database.table("products").insert(product_data).execute()
        second_product = result.data[0]

        # Create collection
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Multi Products"}
        )
        collection_id = create_response.json()["id"]

        # Add multiple products
        response = client.post(
            f"/api/collections/{collection_id}/products",
            headers=auth_headers(test_user),
            json={"product_ids": [test_product["id"], second_product["id"]]},
        )
        assert response.status_code == 200
        data = response.json()
        assert test_product["id"] in data["product_ids"]
        assert second_product["id"] in data["product_ids"]
        assert len(data["product_ids"]) == 2

    def test_add_multiple_products_empty_list(self, client, test_user, auth_headers):
        """Test that adding empty product list works"""
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Empty Add"}
        )
        collection_id = create_response.json()["id"]

        response = client.post(
            f"/api/collections/{collection_id}/products",
            headers=auth_headers(test_user),
            json={"product_ids": []},
        )
        assert response.status_code == 200

    def test_add_multiple_products_requires_ownership(
        self, client, test_user, test_user_2, test_product, auth_headers
    ):
        """Test that only owner can bulk add products"""
        create_response = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Protected"}
        )
        collection_id = create_response.json()["id"]

        response = client.post(
            f"/api/collections/{collection_id}/products",
            headers=auth_headers(test_user_2),
            json={"product_ids": [test_product["id"]]},
        )
        assert response.status_code == 403

    def test_bulk_add_duplicate_product_rejected(self, client, test_user, test_product, auth_headers):
        """Test that bulk-adding a product already in the collection returns 409"""
        collection_id = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Bulk No Dup"}
        ).json()["id"]

        client.post(
            f"/api/collections/{collection_id}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        response = client.post(
            f"/api/collections/{collection_id}/products",
            headers=auth_headers(test_user),
            json={"product_ids": [test_product["id"]]},
        )
        assert response.status_code == 409


class TestProductCollections:
    """Tests for GET /api/products/{slug}/collections endpoint"""

    def test_get_product_collections_public(self, client, test_user, test_product, auth_headers):
        """Test getting public collections containing a product"""
        # Create two public collections with the product
        collection1 = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Collection 1", "is_public": True},
        ).json()

        collection2 = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Collection 2", "is_public": True},
        ).json()

        # Add product to both collections
        client.post(
            f"/api/collections/{collection1['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        client.post(
            f"/api/collections/{collection2['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        # Get collections for product (unauthenticated)
        response = client.get(f"/api/products/{test_product['slug']}/collections")
        assert response.status_code == 200
        collections = response.json()
        assert len(collections) == 2
        collection_names = {c["name"] for c in collections}
        assert "Collection 1" in collection_names
        assert "Collection 2" in collection_names

    def test_get_product_collections_private_filtered(
        self, client, test_user, test_user_2, test_product, auth_headers
    ):
        """Test that private collections are filtered for unauthenticated users"""
        # Create public and private collections
        public_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Public", "is_public": True},
        ).json()

        private_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Private", "is_public": False},
        ).json()

        # Add product to both
        client.post(
            f"/api/collections/{public_collection['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        client.post(
            f"/api/collections/{private_collection['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        # Unauthenticated request should only see public
        response = client.get(f"/api/products/{test_product['slug']}/collections")
        assert response.status_code == 200
        collections = response.json()
        assert len(collections) == 1
        assert collections[0]["name"] == "Public"

    def test_get_product_collections_private_owner_can_see(
        self, client, test_user, test_product, auth_headers
    ):
        """Test that collection owner can see their private collections"""
        # Create private collection
        private_collection = client.post(
            "/api/collections",
            headers=auth_headers(test_user),
            json={"name": "Private", "is_public": False},
        ).json()

        # Add product
        client.post(
            f"/api/collections/{private_collection['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        # Owner should see their private collection
        response = client.get(
            f"/api/products/{test_product['slug']}/collections", headers=auth_headers(test_user)
        )
        assert response.status_code == 200
        collections = response.json()
        assert len(collections) == 1
        assert collections[0]["name"] == "Private"

    def test_get_product_collections_not_found(self, client):
        """Test 404 for non-existent product"""
        response = client.get("/api/products/nonexistent-slug/collections")
        assert response.status_code == 404

    def test_get_product_collections_empty(self, client, test_product):
        """Test empty array when product is not in any collections"""
        response = client.get(f"/api/products/{test_product['slug']}/collections")
        assert response.status_code == 200
        assert response.json() == []


class TestJunctionTableBehavior:
    """Tests for junction table implementation"""

    def test_product_position_maintained(
        self, client, test_user, test_product, auth_headers, sqlite_db
    ):
        """Test that products maintain their insertion order via position field"""
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Ordered Collection"}
        ).json()

        # Create multiple products
        product_ids = []
        for i in range(3):
            product = client.post(
                "/api/products",
                headers=auth_headers(test_user),
                json={
                    "name": f"Product {i}",
                    "source_url": f"https://github.com/test/product-{i}",
                },
            ).json()
            product_ids.append(product["id"])

            # Add to collection
            client.post(
                f"/api/collections/{collection['id']}/products/{product['id']}",
                headers=auth_headers(test_user),
            )

        # Get collection and verify order
        response = client.get(
            f"/api/collections/{collection['id']}", headers=auth_headers(test_user)
        )
        assert response.status_code == 200
        data = response.json()
        assert data["product_ids"] == product_ids

    def test_duplicate_product_rejected(self, client, test_user, test_product, auth_headers):
        """Test that adding the same product twice returns 409"""
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "No Duplicates"}
        ).json()

        first = client.post(
            f"/api/collections/{collection['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        assert first.status_code == 200

        second = client.post(
            f"/api/collections/{collection['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )
        assert second.status_code == 409

    def test_junction_table_cascade_delete(
        self, client, test_user, test_product, auth_headers, sqlite_db
    ):
        """Test that deleting a collection removes junction table entries"""
        collection = client.post(
            "/api/collections", headers=auth_headers(test_user), json={"name": "Temporary"}
        ).json()

        # Add product
        client.post(
            f"/api/collections/{collection['id']}/products/{test_product['id']}",
            headers=auth_headers(test_user),
        )

        # Verify entry exists in collection_entries
        junction_check = (
            sqlite_db.table("collection_entries")
            .select("*")
            .eq("collection_id", collection["id"])
            .execute()
        )
        assert len(junction_check.data) == 1

        # Delete collection
        client.delete(f"/api/collections/{collection['id']}", headers=auth_headers(test_user))

        # Verify entry removed (ON DELETE CASCADE from collections)
        junction_check = (
            sqlite_db.table("collection_entries")
            .select("*")
            .eq("collection_id", collection["id"])
            .execute()
        )
        assert len(junction_check.data) == 0
