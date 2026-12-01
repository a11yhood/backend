"""Unit tests for inline image validation and image serving."""

import base64
import io
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import ValidationError

from main import app
from models.products import ProductImageInput
from services.database import get_db
from services.image_references import get_or_create_image_id
from services.image_validation import MAX_IMAGE_BYTES, InvalidImageError, validate_data_url

pytestmark = pytest.mark.unit


def _image_bytes(image_format: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(buffer, format=image_format)
    return buffer.getvalue()


def _data_url(mime: str, content: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"


@pytest.mark.parametrize(
    ("mime", "image_format", "expected"),
    [
        ("image/png", "PNG", "image/png"),
        ("image/jpeg", "JPEG", "image/jpeg"),
        ("image/jpg", "JPEG", "image/jpeg"),
        ("IMAGE/WEBP", "WEBP", "image/webp"),
        ("image/gif", "GIF", "image/gif"),
    ],
)
def test_allowed_images_pass(mime, image_format, expected):
    assert validate_data_url(_data_url(mime, _image_bytes(image_format)))[0] == expected


@pytest.mark.parametrize(
    ("value", "status"),
    [
        (_data_url("text/html", b"<p>hello</p>"), 415),
        (_data_url("image/svg+xml", b"<svg/>"), 415),
        ("data:,hello", 422),
        ("data:image/png,hello", 422),
        ("data:image/png;base64,!!!!", 422),
        (_data_url("image/png", b"<p>hello</p>"), 422),
        (_data_url("image/png", _image_bytes("JPEG")), 422),
        (_data_url("image/png", b"0" * (MAX_IMAGE_BYTES + 1)), 413),
    ],
)
def test_other_inline_data_is_rejected_before_any_database_call(value, status):
    db = MagicMock()

    with pytest.raises(InvalidImageError) as exc:
        get_or_create_image_id(db, value)

    assert exc.value.status_code == status
    db.table.assert_not_called()


def test_product_image_input_rejects_inline_data():
    with pytest.raises(ValidationError, match="Inline image data is not accepted"):
        ProductImageInput(url=_data_url("image/png", _image_bytes("PNG")))


@pytest.mark.parametrize("url", ["https://example.com/a.png", "/api/images/abc"])
def test_product_image_input_accepts_references(url):
    assert ProductImageInput(url=url).url == url


def _get_image(mime_type: str, content: bytes, payload: str | None = None):
    row = {
        "canonical_url": None,
        "image_data_base64": payload or base64.b64encode(content).decode("ascii"),
        "mime_type": mime_type,
    }
    db = MagicMock()
    query = db.table.return_value.select.return_value.eq.return_value.limit.return_value
    query.execute.return_value.data = [row]
    app.dependency_overrides[get_db] = lambda: db
    try:
        return TestClient(app).get("/api/images/img-1")
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_stored_image_is_served_with_restrictive_headers():
    response = _get_image("image/png", _image_bytes("PNG"))

    assert response.status_code == 200
    assert response.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize("mime_type", ["text/html", "image/svg+xml"])
def test_stored_non_raster_content_is_not_served(mime_type):
    assert _get_image(mime_type, b"<p>hello</p>").status_code == 404


def test_line_wrapped_payload_is_served():
    content = _image_bytes("PNG")
    wrapped = base64.encodebytes(content).decode("ascii")

    assert _get_image("image/png", content, wrapped).content == content


def test_corrupted_payload_is_not_partially_served():
    content = _image_bytes("PNG")
    corrupted = "!!" + base64.b64encode(content).decode("ascii")

    assert _get_image("image/png", content, corrupted).status_code == 500


def test_other_routes_keep_the_default_policy():
    response = TestClient(app).get("/")

    assert "default-src 'self'" in response.headers["content-security-policy"]
