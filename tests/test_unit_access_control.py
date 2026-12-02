"""Unit tests for access checks on users, activities, tags and request review."""

import pytest
from fastapi.testclient import TestClient

from main import app
from services.auth import get_current_user, get_current_user_optional
from services.database import get_db

pytestmark = pytest.mark.unit

ALICE_UUID = "11111111-1111-4111-8111-111111111111"
ADMIN = {"id": "admin-1", "role": "admin"}
MODERATOR = {"id": "mod-1", "role": "moderator"}
ALICE = {"id": ALICE_UUID, "role": "user"}
BOB = {"id": "bob-1", "role": "user"}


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

    def range(self, *_):
        return self

    def order(self, *_, **__):
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def upsert(self, payload, **_):
        self.op, self.payload = "upsert", payload
        return self

    def execute(self):
        rows = self.db.rows.setdefault(self.table, [])
        self.db.calls.append((self.table, self.op))
        if self.op == "upsert":
            rows.append(dict(self.payload))
            return _Response([self.payload])
        matched = [r for r in rows if all(r.get(k) == v for k, v in self.filters.items())]
        if self.op == "update":
            for row in matched:
                row.update(self.payload)
        return _Response([dict(r) for r in matched])


class _Rpc:
    def __init__(self, db):
        self.db = db

    def execute(self):
        return _Response([{"tag_name": "braille"}])


class _FakeDb:
    def __init__(self, **tables):
        self.rows = {name: [dict(r) for r in rows] for name, rows in tables.items()}
        self.calls = []

    def table(self, name):
        return _Query(self, name)

    def rpc(self, name, params):
        self.calls.append(("rpc", name))
        return _Rpc(self)


def _call(method, path, db, user=None, **kwargs):
    app.dependency_overrides[get_db] = lambda: db
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_current_user_optional] = lambda: user
    else:
        app.dependency_overrides[get_current_user_optional] = lambda: None
    try:
        return getattr(TestClient(app), method)(path, **kwargs)
    finally:
        for dep in (get_db, get_current_user, get_current_user_optional):
            app.dependency_overrides.pop(dep, None)


# --- users -----------------------------------------------------------------

USERS = [
    {
        "id": ALICE_UUID,
        "username": "alice",
        "role": "user",
        "email": "alice@example.com",
        "preferences": {"theme": "dark"},
    }
]


@pytest.mark.parametrize("identifier", ["alice", ALICE_UUID])
def test_user_lookup_hides_private_fields_from_visitors(identifier):
    response = _call("get", f"/api/users/{identifier}", _FakeDb(users=USERS))
    assert response.status_code == 200
    body = response.json()
    assert body["username"] == "alice"
    assert body["email"] is None
    assert body["preferences"] is None


def test_user_lookup_hides_private_fields_from_other_users():
    body = _call("get", "/api/users/alice", _FakeDb(users=USERS), user=BOB).json()
    assert body["email"] is None and body["preferences"] is None


@pytest.mark.parametrize("viewer", [ALICE, ADMIN])
def test_user_lookup_shows_private_fields_to_self_and_admin(viewer):
    body = _call("get", "/api/users/alice", _FakeDb(users=USERS), user=viewer).json()
    assert body["email"] == "alice@example.com"
    assert body["preferences"] == {"theme": "dark"}


# --- activities ------------------------------------------------------------

ACTIVITIES = [
    {"id": "a1", "user_id": ALICE_UUID, "type": "rating", "timestamp": "2026-01-01T00:00:00+00:00"},
    {"id": "a2", "user_id": "bob-1", "type": "rating", "timestamp": "2026-01-02T00:00:00+00:00"},
]


def test_activities_require_sign_in():
    db = _FakeDb(user_activities=ACTIVITIES)
    assert _call("get", "/api/activities", db).status_code in (401, 403)
    assert _call("get", "/api/activities/a1", db).status_code in (401, 403)


def test_activities_list_is_limited_to_own_for_regular_users():
    response = _call("get", "/api/activities", _FakeDb(user_activities=ACTIVITIES), user=ALICE)
    assert response.status_code == 200
    assert {a["id"] for a in response.json()} == {"a1"}


def test_activities_for_someone_else_are_refused():
    response = _call(
        "get", "/api/activities?user_id=bob-1", _FakeDb(user_activities=ACTIVITIES), user=ALICE
    )
    assert response.status_code == 403


@pytest.mark.parametrize("viewer", [ADMIN, MODERATOR])
def test_staff_can_list_any_users_activities(viewer):
    response = _call(
        "get", "/api/activities?user_id=bob-1", _FakeDb(user_activities=ACTIVITIES), user=viewer
    )
    assert response.status_code == 200
    assert {a["id"] for a in response.json()} == {"a2"}


def test_single_activity_belongs_to_its_owner():
    db = _FakeDb(user_activities=ACTIVITIES)
    assert _call("get", "/api/activities/a1", db, user=ALICE).status_code == 200
    assert _call("get", "/api/activities/a2", db, user=ALICE).status_code == 404
    assert _call("get", "/api/activities/a2", db, user=ADMIN).status_code == 200


# --- tags ------------------------------------------------------------------


@pytest.mark.parametrize("viewer", [None, ALICE])
def test_banned_tags_refused_before_any_query(viewer):
    db = _FakeDb(products=[], product_tags=[])
    response = _call("get", "/api/products/tags?include_banned=true", db, user=viewer)
    assert response.status_code == 403
    assert db.calls == []


def test_banned_tags_allowed_for_moderators():
    db = _FakeDb(products=[], product_tags=[])
    response = _call("get", "/api/products/tags?include_banned=true", db, user=MODERATOR)
    assert response.status_code == 200
    assert ("rpc", "get_product_tags_filtered") in db.calls


def test_public_tags_still_work_without_sign_in():
    response = _call("get", "/api/products/tags", _FakeDb())
    assert response.status_code == 200
    assert response.json() == {"tags": ["braille"]}


# --- request review --------------------------------------------------------


def _request(**overrides):
    return {
        "id": "r1",
        "type": "product-ownership",
        "product_id": "p1",
        "user_id": ALICE_UUID,
        "status": "pending",
        "created_at": "2026-01-01T00:00:00+00:00",
        **overrides,
    }


def _review(db, user, status="approved", request_id="r1"):
    return _call("patch", f"/api/requests/{request_id}", db, user=user, json={"status": status})


def _db(**request_overrides):
    return _FakeDb(
        user_requests=[_request(**request_overrides)],
        products=[{"id": "p1"}],
        users=[{"id": ALICE_UUID}],
        product_editors=[],
    )


def test_approving_grants_access_and_marks_the_request():
    db = _db()
    response = _review(db, ADMIN)
    assert response.status_code == 200
    assert db.rows["user_requests"][0]["status"] == "approved"
    assert db.rows["product_editors"] == [
        {"product_id": "p1", "user_id": ALICE_UUID, "created_at": db.rows["product_editors"][0]["created_at"]}
    ]


@pytest.mark.parametrize("status", ["approved", "rejected"])
def test_reviewed_requests_cannot_be_reviewed_again(status):
    db = _db(status="rejected")
    response = _review(db, ADMIN, status=status)
    assert response.status_code == 409
    assert db.rows["product_editors"] == []
    assert db.rows["user_requests"][0]["status"] == "rejected"


@pytest.mark.parametrize("request_type", ["admin", "moderator"])
@pytest.mark.parametrize("status", ["approved", "rejected"])
def test_moderators_cannot_review_role_requests(request_type, status):
    db = _db(type=request_type)
    response = _review(db, MODERATOR, status=status)
    assert response.status_code == 403
    assert db.rows["user_requests"][0]["status"] == "pending"


def test_a_failed_grant_leaves_the_request_pending(monkeypatch):
    from routers import requests as requests_router

    def boom(*_, **__):
        raise RuntimeError("grant failed")

    monkeypatch.setattr(requests_router, "_grant_permission", boom)
    db = _db()
    with pytest.raises(RuntimeError):
        _review(db, ADMIN)
    row = db.rows["user_requests"][0]
    assert row["status"] == "pending"
    assert row["reviewed_by"] is None
