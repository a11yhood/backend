"""Unit tests for permissions when a submitted product already exists."""

import pytest
from fastapi import HTTPException

from models.products import ProductCreate
from routers import products as products_router

pytestmark = pytest.mark.unit

URL = "https://github.com/example/tool"


class _Response:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters = db, table, {}
        self.op, self.payload = "select", None

    def select(self, *_):
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def limit(self, _):
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def upsert(self, payload, **_):
        self.op, self.payload = "upsert", payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        rows = [
            row
            for row in self.db.rows.get(self.table, [])
            if all(row.get(k) == v for k, v in self.filters.items())
        ]
        if self.op != "select":
            self.db.writes.append((self.table, self.op))
            if self.op == "update":
                return _Response([{**row, **self.payload} for row in rows])
            return _Response([self.payload])
        return _Response([dict(row) for row in rows])


class _FakeDb:
    def __init__(self, products, editors=()):
        self.rows = {"products": list(products), "product_editors": list(editors)}
        self.writes = []

    def table(self, name):
        return _Query(self, name)


def _product(**overrides):
    return {
        "id": "p1",
        "slug": "tool",
        "name": "Tool",
        "source": "GitHub",
        "source_url": URL,
        "external_id": "42",
        "created_by": "owner",
        "banned": False,
        **overrides,
    }


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    async def no_enrichment(*_):
        return None

    monkeypatch.setattr(products_router, "_resolve_source_for_url", lambda *_, **__: "GitHub")
    monkeypatch.setattr(products_router, "_enrich_manual_product_metadata", no_enrichment)
    monkeypatch.setattr(products_router, "_attach_product_image_url", lambda *_: None)
    monkeypatch.setattr(products_router, "_get_product_editor_ids", lambda *_: [])
    monkeypatch.setattr(products_router, "get_product_tag_rows", lambda *_: [])
    monkeypatch.setattr(products_router, "set_product_tags", lambda *_: None)


async def _submit(db, user_id, role="user", **fields):
    payload = ProductCreate(name="New name", source_url=fields.pop("source_url", URL), **fields)
    return await products_router.create_product(payload, {"id": user_id, "role": role}, db)


@pytest.mark.parametrize("created_by", ["owner", None])
async def test_user_without_edit_access_gets_409_and_nothing_is_written(created_by):
    db = _FakeDb([_product(created_by=created_by)])

    with pytest.raises(HTTPException) as exc:
        await _submit(db, "stranger", image={"url": "https://example.com/a.png", "alt": "x"})

    assert exc.value.status_code == 409
    assert db.writes == []


async def test_match_by_external_id_requires_edit_access():
    db = _FakeDb([_product()])

    with pytest.raises(HTTPException) as exc:
        await _submit(
            db, "stranger", external_id="42", source_url="https://github.com/example/other"
        )

    assert exc.value.status_code == 409
    assert db.writes == []


async def test_every_matched_product_requires_edit_access():
    mine = _product(
        id="p2", external_id="7", created_by="stranger",
        source_url="https://github.com/example/mine",
    )
    db = _FakeDb([mine, _product()])

    with pytest.raises(HTTPException) as exc:
        await _submit(db, "stranger", external_id="7")

    assert exc.value.status_code == 409
    assert db.writes == []


async def test_external_id_found_by_enrichment_is_checked(monkeypatch):
    async def enrich(db, source, url, product, db_data):
        db_data["external_id"] = "42"
        return {"url": "https://example.com/a.png", "alt": None}

    monkeypatch.setattr(products_router, "_enrich_manual_product_metadata", enrich)
    db = _FakeDb([_product()])

    with pytest.raises(HTTPException) as exc:
        await _submit(db, "stranger", source_url="https://github.com/example/renamed")

    assert exc.value.status_code == 409
    assert db.writes == []


@pytest.mark.parametrize(
    ("user_id", "role", "editors"),
    [
        ("owner", "user", []),
        ("helper", "user", [{"product_id": "p1", "user_id": "helper"}]),
        ("mod", "moderator", []),
        ("boss", "admin", []),
    ],
)
async def test_permitted_users_update_without_gaining_editor_rows(user_id, role, editors):
    db = _FakeDb([_product()], editors)

    result = await _submit(db, user_id, role)

    assert result["name"] == "New name"
    assert db.writes == [("products", "update")]


def test_external_id_match_comes_before_url_match():
    by_url = _product(id="url-match", external_id="1")
    by_external_id = _product(
        id="id-match", external_id="42", source_url="https://github.com/example/moved"
    )
    db = _FakeDb([by_url, by_external_id])

    matches = products_router._find_matching_products(
        db, {"source": "GitHub", "external_id": "42", "source_url": URL}
    )

    assert [match["id"] for match in matches] == ["id-match", "url-match"]


async def test_banned_product_cannot_be_resubmitted_even_by_admin():
    db = _FakeDb([_product(banned=True)])

    with pytest.raises(HTTPException) as exc:
        await _submit(db, "boss", "admin")

    assert exc.value.status_code == 403
    assert db.writes == []
