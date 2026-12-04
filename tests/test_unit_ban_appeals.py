"""Unit tests for ban appeals (a11yhood.github.io#509)."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException

from routers import products as products_router
from routers import requests as requests_router

pytestmark = pytest.mark.unit

BANNED_AT = datetime(2026, 12, 1, tzinfo=UTC)
LATER = (BANNED_AT + timedelta(days=1)).isoformat()
EARLIER = (BANNED_AT - timedelta(days=1)).isoformat()

USER = {"id": "appellant", "role": "user"}
MODERATOR = {"id": "mod", "role": "moderator"}


class _Response:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.filters, self.excludes = {}, {}
        self.op, self.payload = "select", None

    def select(self, *_):
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def neq(self, column, value):
        self.excludes[column] = value
        return self

    def limit(self, _):
        return self

    def order(self, *_, **__):
        return self

    def update(self, payload):
        self.op, self.payload = "update", payload
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def upsert(self, payload, **_):
        self.op, self.payload = "insert", payload
        return self

    def _matches(self, row):
        return all(row.get(k) == v for k, v in self.filters.items()) and all(
            row.get(k) != v for k, v in self.excludes.items()
        )

    def execute(self):
        rows = self.db.rows.setdefault(self.table, [])
        if self.op == "insert":
            row = {"id": f"r{len(rows) + 1}", **self.payload}
            rows.append(row)
            return _Response([dict(row)])
        matched = [r for r in rows if self._matches(r)]
        if self.op == "update":
            for row in matched:
                row.update(self.payload)
        return _Response([dict(r) for r in matched])


class _FakeDb:
    def __init__(self, product=None, requests=()):
        self.rows = {
            "products": [product] if product else [],
            "product_editors": [],
            "user_requests": [dict(r) for r in requests],
        }

    def table(self, name):
        return _Query(self, name)


def _product(**overrides):
    return {
        "id": "p1",
        "created_by": "maker",
        "banned": True,
        "banned_at": BANNED_AT.isoformat(),
        "banned_reason": "Not an assistive product",
        **overrides,
    }


def _appeal(**overrides):
    return {
        "id": "a1",
        "type": "ban-appeal",
        "user_id": "appellant",
        "product_id": "p1",
        "reason": "It is a switch adapter",
        "status": "pending",
        "created_at": LATER,
        **overrides,
    }


@pytest.fixture(autouse=True)
def _no_visibility_wait(monkeypatch):
    monkeypatch.setattr(requests_router, "wait_for_row_visibility", lambda *_, **__: None)


def _create(db, **fields):
    payload = {"type": "ban-appeal", "product_id": "p1", "reason": "It is a switch adapter"}
    payload.update(fields)
    return requests_router.create_user_request(
        requests_router.UserRequestCreate(**payload), USER, db
    )


def _review(db, status, request_id="a1", note=None):
    return requests_router.update_user_request(
        request_id,
        requests_router.UserRequestUpdate(status=status, reviewer_note=note),
        MODERATOR,
        db,
    )


# --- Filing an appeal -------------------------------------------------------


def test_signed_in_user_can_appeal_a_banned_product():
    db = _FakeDb(_product())

    created = _create(db, reason="  It is a switch adapter  ")

    assert created["type"] == "ban-appeal"
    assert created["status"] == "pending"
    assert created["reason"] == "It is a switch adapter"
    # A banned product is never auto-granted like an unowned product claim.
    assert db.rows["product_editors"] == []


@pytest.mark.parametrize(
    ("db", "fields", "status"),
    [
        (_FakeDb(_product(banned=False)), {}, 400),
        (_FakeDb(None), {}, 404),
        (_FakeDb(_product()), {"product_id": None}, 400),
        (_FakeDb(_product()), {"reason": "   "}, 400),
        (_FakeDb(_product()), {"reason": "x" * 2001}, 400),
    ],
    ids=["not-banned", "missing-product", "no-product-id", "blank-reason", "too-long"],
)
def test_invalid_appeals_are_refused(db, fields, status):
    with pytest.raises(HTTPException) as exc:
        _create(db, **fields)

    assert exc.value.status_code == status
    assert db.rows["user_requests"] == []


def test_one_pending_appeal_per_user_per_product():
    db = _FakeDb(_product(), [_appeal()])
    db.rows["products"].append(_product(id="p2"))

    with pytest.raises(HTTPException) as exc:
        _create(db)
    assert exc.value.status_code == 400

    # A pending appeal for p1 doesn't block appealing a different product.
    assert _create(db, product_id="p2")["product_id"] == "p2"


def test_rejected_appeal_of_the_current_ban_cannot_be_refiled():
    db = _FakeDb(_product(), [_appeal(status="rejected")])

    with pytest.raises(HTTPException) as exc:
        _create(db)

    assert exc.value.status_code == 400
    assert "already been reviewed" in exc.value.detail


def test_rejected_appeal_of_an_earlier_ban_does_not_block_a_new_one():
    db = _FakeDb(_product(), [_appeal(status="rejected", created_at=EARLIER)])

    assert _create(db)["status"] == "pending"


# --- Reviewing an appeal ----------------------------------------------------


def test_approving_an_appeal_unbans_the_product_and_closes_other_appeals():
    other = _appeal(id="a2", user_id="someone-else")
    db = _FakeDb(_product(), [_appeal(), other])

    result = _review(db, "approved")

    assert result["status"] == "approved"
    product = db.rows["products"][0]
    assert product["banned"] is False
    assert product["banned_reason"] is None and product["banned_at"] is None
    assert [r["status"] for r in db.rows["user_requests"]] == ["approved", "approved"]


def test_an_appeal_filed_before_a_new_ban_cannot_lift_it():
    db = _FakeDb(_product(), [_appeal(created_at=EARLIER)])

    with pytest.raises(HTTPException) as exc:
        _review(db, "approved")

    assert exc.value.status_code == 409
    assert db.rows["products"][0]["banned"] is True
    # The claim is undone so the moderator can reject it instead.
    assert db.rows["user_requests"][0]["status"] == "pending"


@pytest.mark.parametrize("product_id", [None, "deleted"])
def test_approving_an_appeal_for_a_deleted_product_fails_cleanly(product_id):
    db = _FakeDb(_product(), [_appeal(product_id=product_id)])

    with pytest.raises(HTTPException) as exc:
        _review(db, "approved")

    assert exc.value.status_code == 409
    assert db.rows["user_requests"][0]["status"] == "pending"


def test_rejection_keeps_the_ban_and_records_the_reviewer_note():
    db = _FakeDb(_product(), [_appeal()])

    result = _review(db, "rejected", note="  The listing is a toy, not assistive tech  ")

    assert result["status"] == "rejected"
    assert result["reviewer_note"] == "The listing is a toy, not assistive tech"
    assert db.rows["products"][0]["banned"] is True


def test_regular_users_cannot_review_appeals():
    db = _FakeDb(_product(), [_appeal(user_id="someone-else")])

    with pytest.raises(HTTPException) as exc:
        requests_router.update_user_request(
            "a1", requests_router.UserRequestUpdate(status="approved"), USER, db
        )

    assert exc.value.status_code == 403
    assert db.rows["products"][0]["banned"] is True


def test_reviewer_note_has_a_length_limit():
    with pytest.raises(ValueError):
        requests_router.UserRequestUpdate(status="rejected", reviewer_note="x" * 1001)


def test_manual_unban_resolves_pending_appeals():
    db = _FakeDb(_product(), [_appeal(), _appeal(id="a2", product_id="p2")])

    requests_router.resolve_pending_ban_appeals(db, "p1", "mod")

    statuses = {r["id"]: r["status"] for r in db.rows["user_requests"]}
    assert statuses == {"a1": "approved", "a2": "pending"}
    assert db.rows["user_requests"][0]["reviewed_by"] == "mod"


def test_approval_does_not_lift_a_ban_that_changed_during_review():
    db = _FakeDb(_product(), [_appeal()])
    original_table = db.table

    def table(name):
        query = original_table(name)
        if name == "products":
            original_execute = query.execute

            def execute():
                result = original_execute()
                if query.op == "select":
                    # A moderator re-bans the product right after the appeal check reads it.
                    db.rows["products"][0]["banned_at"] = LATER
                return result

            query.execute = execute
        return query

    db.table = table

    with pytest.raises(HTTPException) as exc:
        _review(db, "approved")

    assert exc.value.status_code == 409
    assert db.rows["products"][0]["banned"] is True
    assert db.rows["user_requests"][0]["status"] == "pending"


def test_failed_grant_without_a_note_does_not_touch_reviewer_note():
    db = _FakeDb(_product(), [_appeal(product_id=None)])

    with pytest.raises(HTTPException):
        _review(db, "approved")

    assert "reviewer_note" not in db.rows["user_requests"][0]


def test_appeal_for_a_malformed_product_id_is_not_found():
    db = _FakeDb(_product())
    original_table = db.table

    def table(name):
        query = original_table(name)
        if name == "products":

            def execute():
                raise RuntimeError("invalid input syntax for type uuid")

            query.execute = execute
        return query

    db.table = table

    with pytest.raises(HTTPException) as exc:
        _create(db, product_id="not-a-uuid")

    assert exc.value.status_code == 404


async def test_rebanning_a_banned_product_keeps_the_original_ban_time(monkeypatch):
    db = _FakeDb(_product(slug="switch-adapter"), [_appeal()])
    monkeypatch.setattr(products_router, "_normalize_product", lambda product, _db: product)

    await products_router.ban_product("switch-adapter", {"reason": "Updated reason"}, MODERATOR, db)

    product = db.rows["products"][0]
    assert product["banned_reason"] == "Updated reason"
    assert product["banned_at"] == BANNED_AT.isoformat()
    # The pending appeal was filed after the (unchanged) ban time, so it can still be approved.
    assert _review(db, "approved")["status"] == "approved"
