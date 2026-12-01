"""Unit tests for claiming products that nobody owns."""

import pytest
from fastapi import HTTPException

from routers import products as products_router
from routers import requests as requests_router

pytestmark = pytest.mark.unit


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

    def upsert(self, payload, **_):
        self.op, self.payload = "upsert", payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        rows = self.db.rows.setdefault(self.table, [])
        if self.op == "upsert":
            rows.append(dict(self.payload))
            return _Response([self.payload])
        matched = [r for r in rows if all(r.get(k) == v for k, v in self.filters.items())]
        if self.op == "update":
            for row in matched:
                row.update(self.payload)
        if self.op == "delete":
            self.db.rows[self.table] = [r for r in rows if r not in matched]
        return _Response([dict(r) for r in matched])


class _FakeDb:
    def __init__(self, product, editors=()):
        self.rows = {
            "products": [product],
            "product_editors": list(editors),
            "user_requests": [dict(REQUEST)],
        }

    def table(self, name):
        return _Query(self, name)


REQUEST = {
    "id": "r1",
    "type": "product-ownership",
    "product_id": "p1",
    "user_id": "claimant",
    "status": "pending",
}


def _product(**overrides):
    return {"id": "p1", "created_by": None, "banned": False, **overrides}


@pytest.fixture(autouse=True)
def _no_visibility_wait(monkeypatch):
    monkeypatch.setattr(requests_router, "wait_for_row_visibility", lambda *_, **__: None)


def test_request_for_unowned_product_is_approved_and_grants_editing():
    db = _FakeDb(_product())

    result = requests_router._approve_if_unowned(db, dict(REQUEST))

    assert result["status"] == "approved"
    assert result.get("reviewed_by") is None
    assert [e["user_id"] for e in db.rows["product_editors"]] == ["claimant"]


@pytest.mark.parametrize(
    ("product", "editors"),
    [
        (_product(created_by="someone"), []),
        (_product(), [{"product_id": "p1", "user_id": "someone"}]),
        (_product(banned=True), []),
    ],
    ids=["has-creator", "has-editor", "banned"],
)
def test_other_requests_stay_pending(product, editors):
    db = _FakeDb(product, editors)

    result = requests_router._approve_if_unowned(db, dict(REQUEST))

    assert result["status"] == "pending"
    assert db.rows["product_editors"] == editors


def test_other_request_types_are_not_approved():
    db = _FakeDb(_product())

    result = requests_router._approve_if_unowned(db, {**REQUEST, "type": "moderator"})

    assert result["status"] == "pending"
    assert db.rows["product_editors"] == []


@pytest.mark.parametrize("failure", ["raises", "matches-nothing"])
def test_grant_is_undone_when_the_approval_cannot_be_recorded(failure):
    db = _FakeDb(_product())
    if failure == "matches-nothing":
        db.rows["user_requests"] = []
    else:
        original = db.table

        def table(name):
            if name == "user_requests":
                raise RuntimeError("database unavailable")
            return original(name)

        db.table = table

    result = requests_router._approve_if_unowned(db, dict(REQUEST))

    assert result["status"] == "pending"
    assert db.rows["product_editors"] == []


async def test_editor_cannot_delete_a_product_without_creator(monkeypatch):
    db = _FakeDb(_product(), [{"product_id": "p1", "user_id": "claimant"}])
    monkeypatch.setattr(products_router, "_get_product_by_id", lambda *_: db.rows["products"][0])

    with pytest.raises(HTTPException) as exc:
        await products_router.delete_product("p1", {"id": "claimant", "role": "user"}, db)

    assert exc.value.status_code == 403
    assert db.rows["products"]
