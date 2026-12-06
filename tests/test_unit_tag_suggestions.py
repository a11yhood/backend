"""Unit tests for suggested tags with human review (a11yhood.github.io#510)."""

import pytest
from fastapi.testclient import TestClient

from main import app
from services.auth import get_current_user
from services.database import get_db
from services.tag_suggester import LexiconEntry, suggest_tags, tag_key

pytestmark = pytest.mark.unit

USER = {"id": "reviewer", "role": "user"}
PRODUCT_ID = "11111111-1111-1111-1111-111111111111"


# --- The matcher ---------------------------------------------------------------


def _tags(suggestions):
    return [s.tag for s in suggestions]


def test_suggests_tags_from_name_and_description_with_the_words_that_matched():
    suggestions = suggest_tags(
        "Wheelchair cup holder",
        "A clip-on holder for people with **limited mobility** and weak grip.",
    )

    assert [(s.tag, s.field, s.matched_text) for s in suggestions] == [
        ("wheelchair", "name", "wheelchair"),
        ("mobility aid", "description", "limited mobility"),
        ("grip aid", "description", "weak grip"),
    ]
    assert suggestions[0].as_dict()["method"] == "lexicon"


def test_matches_a_plural_last_word_but_not_inside_other_words():
    assert _tags(suggest_tags("Prosthetic hands for kids", "")) == ["prosthetic"]
    assert _tags(suggest_tags("Cane tips", "")) == ["cane"]
    # "arcane" contains "cane"; "computer vision" contains "vision".
    assert suggest_tags("Arcane tome", "A computer vision demo") == []


def test_exact_entries_do_not_match_other_word_forms():
    # Window blinds aren't about blindness; "deafen" isn't "deaf".
    assert suggest_tags("Window blinds clip", "Deafen the room") == []
    assert _tags(suggest_tags("Board game for blind players", "")) == ["blind"]


def test_ignores_links_and_markup():
    assert suggest_tags("Phone stand", "See https://example.com/braille-keyboard for details") == []


def test_leaves_out_tags_the_product_has_or_someone_reviewed():
    name, description = "Braille labels for a wheelchair", "Helps blind users."
    assert _tags(suggest_tags(name, description)) == ["wheelchair", "braille", "blind"]
    # Compared loosely: case, hyphens and spacing don't matter.
    assert _tags(
        suggest_tags(name, description, existing_tags=["WheelChair "], reviewed_tags=["BLIND"])
    ) == ["braille"]


def test_name_matches_rank_first_and_the_list_is_capped():
    lexicon = tuple(LexiconEntry(f"tag {i}", (f"word{i}",)) for i in range(5))
    suggestions = suggest_tags("word4", "word0 word1 word2 word3", lexicon=lexicon, limit=3)
    assert [(s.tag, s.field) for s in suggestions] == [
        ("tag 4", "name"),
        ("tag 0", "description"),
        ("tag 1", "description"),
    ]


def test_tag_key_ignores_case_hyphens_and_spacing():
    assert tag_key("Hearing-Aid") == tag_key("hearing  aid") == "hearing aid"


# --- The endpoints, with an in-memory database ------------------------------------


class _Response:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, table):
        self.db, self.table = db, table
        self.conditions = []
        self.op, self.payload = "select", None

    def select(self, *_):
        return self

    def eq(self, column, value):
        self.conditions.append(lambda row: row.get(column) == value)
        return self

    def in_(self, column, values):
        values = list(values)
        self.conditions.append(lambda row: row.get(column) in values)
        return self

    def ilike(self, column, pattern):
        self.conditions.append(lambda row: str(row.get(column, "")).lower() == pattern.lower())
        return self

    def limit(self, _):
        return self

    def insert(self, payload):
        self.op, self.payload = "insert", payload
        return self

    def delete(self):
        self.op = "delete"
        return self

    def execute(self):
        rows = self.db.rows.setdefault(self.table, [])
        if self.op == "insert":
            row = {"id": f"{self.table}-{len(rows) + 1}", **self.payload}
            if self.table == "tag_suggestion_reviews" and any(
                r["product_id"] == row["product_id"] and r["tag_name"] == row["tag_name"]
                for r in rows
            ):
                raise RuntimeError("duplicate key value violates unique constraint")
            rows.append(row)
            return _Response([dict(row)])
        matched = [r for r in rows if all(cond(r) for cond in self.conditions)]
        if self.op == "delete":
            self.db.rows[self.table] = [r for r in rows if r not in matched]
        return _Response([dict(r) for r in matched])


class _FakeDb:
    def __init__(self, product=None, tags=(), product_tags=(), reviews=()):
        self.rows = {
            "products": [product] if product else [],
            "tags": [dict(t) for t in tags],
            "product_tags": [dict(pt) for pt in product_tags],
            "tag_suggestion_reviews": [dict(r) for r in reviews],
        }

    def table(self, name):
        return _Query(self, name)


def _product(**overrides):
    return {
        "id": PRODUCT_ID,
        "name": "Switch adapter for a wheelchair",
        "description": "Lets people with limited mobility use an adaptive switch.",
        "banned": False,
        **overrides,
    }


def _call(db, method, path, user=USER, **kwargs):
    app.dependency_overrides[get_db] = lambda: db
    if user:
        app.dependency_overrides[get_current_user] = lambda: user
    try:
        return getattr(TestClient(app), method)(path, **kwargs)
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


SUGGESTIONS = f"/api/products/{PRODUCT_ID}/tag-suggestions"
REVIEW = f"{SUGGESTIONS}/review"


def _suggested(db):
    response = _call(db, "get", SUGGESTIONS, user=None)
    assert response.status_code == 200
    return [s["tag"] for s in response.json()["suggestions"]]


def test_anyone_can_read_suggestions_without_signing_in():
    response = _call(_FakeDb(_product()), "get", SUGGESTIONS, user=None)

    assert response.status_code == 200
    assert response.json() == {
        "product_id": PRODUCT_ID,
        "suggestions": [
            {
                "tag": "wheelchair",
                "field": "name",
                "matched_text": "wheelchair",
                "method": "lexicon",
            },
            {
                "tag": "adaptive switch",
                "field": "name",
                "matched_text": "switch adapter",
                "method": "lexicon",
            },
            {
                "tag": "mobility aid",
                "field": "description",
                "matched_text": "limited mobility",
                "method": "lexicon",
            },
        ],
    }


def test_suggestions_leave_out_existing_and_reviewed_tags():
    db = _FakeDb(
        _product(),
        tags=[{"id": "t1", "name": "Wheelchair"}],
        product_tags=[{"product_id": PRODUCT_ID, "tag_id": "t1"}],
        reviews=[{"product_id": PRODUCT_ID, "tag_name": "mobility aid", "decision": "rejected"}],
    )
    assert _suggested(db) == ["adaptive switch"]


def test_banned_products_get_no_suggestions_and_unknown_ones_404():
    assert _suggested(_FakeDb(_product(banned=True))) == []
    assert _call(_FakeDb(), "get", SUGGESTIONS, user=None).status_code == 404
    assert (
        _call(
            _FakeDb(_product()), "get", "/api/products/not-a-uuid/tag-suggestions", user=None
        ).status_code
        == 404
    )


def test_reviewing_requires_signing_in():
    response = _call(
        _FakeDb(_product()),
        "post",
        REVIEW,
        user=None,
        json={"tag": "wheelchair", "decision": "accepted"},
    )
    assert response.status_code == 401


def test_accepting_adds_the_tag_reusing_an_existing_tag_and_records_the_decision():
    db = _FakeDb(_product(), tags=[{"id": "t9", "name": "WheelChair"}])

    response = _call(db, "post", REVIEW, json={"tag": "wheelchair", "decision": "accepted"})

    assert response.status_code == 200
    assert response.json() == {
        "product_id": PRODUCT_ID,
        "tag": "wheelchair",
        "decision": "accepted",
        "tags": ["WheelChair"],
    }
    assert db.rows["product_tags"] == [
        {"id": "product_tags-1", "product_id": PRODUCT_ID, "tag_id": "t9"}
    ]
    assert len(db.rows["tags"]) == 1
    [review] = db.rows["tag_suggestion_reviews"]
    assert review["decision"] == "accepted"
    assert review["reviewed_by"] == "reviewer"
    assert review["matched_text"] == "wheelchair"
    assert review["field"] == "name"
    assert "wheelchair" not in _suggested(db)


def test_accepting_creates_the_tag_when_it_does_not_exist():
    db = _FakeDb(_product())

    response = _call(db, "post", REVIEW, json={"tag": "Adaptive Switch", "decision": "accepted"})

    assert response.status_code == 200
    assert response.json()["tags"] == ["adaptive switch"]
    assert [t["name"] for t in db.rows["tags"]] == ["adaptive switch"]


def test_rejecting_records_the_decision_without_tagging():
    db = _FakeDb(_product())

    response = _call(db, "post", REVIEW, json={"tag": "mobility aid", "decision": "rejected"})

    assert response.status_code == 200
    assert response.json()["tags"] == []
    assert db.rows["product_tags"] == []
    assert db.rows["tag_suggestion_reviews"][0]["decision"] == "rejected"
    assert "mobility aid" not in _suggested(db)


def test_a_suggestion_is_reviewed_only_once():
    db = _FakeDb(_product())
    assert (
        _call(db, "post", REVIEW, json={"tag": "wheelchair", "decision": "rejected"}).status_code
        == 200
    )

    again = _call(db, "post", REVIEW, json={"tag": "wheelchair", "decision": "accepted"})

    assert again.status_code == 409
    assert "Reload" in again.json()["detail"]
    assert db.rows["product_tags"] == []


def test_a_concurrent_review_of_the_same_suggestion_gets_409(monkeypatch):
    from routers import tag_suggestions as router

    db = _FakeDb(_product())
    # Someone else's review lands between computing suggestions and recording this one.
    monkeypatch.setattr(router, "_reviewed_tags", lambda *_: [])
    db.rows["tag_suggestion_reviews"].append(
        {"id": "other", "product_id": PRODUCT_ID, "tag_name": "wheelchair", "decision": "rejected"}
    )

    response = _call(db, "post", REVIEW, json={"tag": "wheelchair", "decision": "accepted"})

    assert response.status_code == 409
    assert "already reviewed" in response.json()["detail"]
    assert db.rows["product_tags"] == []


def test_tags_that_are_not_suggested_cannot_be_reviewed():
    response = _call(
        _FakeDb(_product()), "post", REVIEW, json={"tag": "featured", "decision": "accepted"}
    )
    assert response.status_code == 409


def test_banned_and_missing_products_cannot_be_reviewed():
    body = {"tag": "wheelchair", "decision": "accepted"}
    assert _call(_FakeDb(_product(banned=True)), "post", REVIEW, json=body).status_code == 403
    assert _call(_FakeDb(), "post", REVIEW, json=body).status_code == 404


def test_invalid_decisions_are_rejected():
    response = _call(
        _FakeDb(_product()), "post", REVIEW, json={"tag": "wheelchair", "decision": "maybe"}
    )
    assert response.status_code == 422


def test_a_failed_tag_write_undoes_the_decision(monkeypatch):
    from routers import tag_suggestions as router

    def fail(*_):
        raise RuntimeError("tags unavailable")

    monkeypatch.setattr(router, "_tag_id_for", fail)
    db = _FakeDb(_product())

    response = _call(db, "post", REVIEW, json={"tag": "wheelchair", "decision": "accepted"})

    assert response.status_code == 500
    assert response.json()["detail"] == "Failed to add the tag"
    assert db.rows["tag_suggestion_reviews"] == []
    assert "wheelchair" in _suggested(db)
