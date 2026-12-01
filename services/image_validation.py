"""Validation for image bytes stored in the ``images`` table."""

import base64
import binascii
import io
import warnings

from fastapi import HTTPException
from PIL import Image

MAX_IMAGE_BYTES: int = 2 * 1024 * 1024  # 2 MB

_FORMAT_TO_MIME = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "WEBP": "image/webp",
    "GIF": "image/gif",
}

# Raster types that may be stored inline and served from this API.
INLINE_MIME_TYPES: frozenset[str] = frozenset(_FORMAT_TO_MIME.values())


class InvalidImageError(HTTPException):
    """An inline image failed validation."""

    def __init__(self, message: str, status_code: int = 422):
        super().__init__(status_code=status_code, detail=message)


def normalize_mime_type(value: str | None) -> str:
    mime = (value or "").split(";")[0].strip().lower()
    return "image/jpeg" if mime == "image/jpg" else mime


def validate_data_url(data_url: str) -> tuple[str, str]:
    """Return (mime_type, base64_payload) for a valid inline image, else raise.

    Requires a base64 data URL of an allowed raster type, at most MAX_IMAGE_BYTES,
    whose contents decode as the declared type.
    """
    metadata, separator, payload = data_url.partition(",")
    parts = [part.strip().lower() for part in metadata[len("data:") :].split(";")]
    if not separator or parts[-1] != "base64":
        raise InvalidImageError("Inline images must be base64 data URLs.")

    mime = normalize_mime_type(parts[0])
    if mime not in INLINE_MIME_TYPES:
        raise InvalidImageError(
            f"Unsupported image type. Allowed types: {', '.join(sorted(INLINE_MIME_TYPES))}",
            status_code=415,
        )

    payload = "".join(payload.split())
    too_large = InvalidImageError("Image exceeds the 2MB limit.", status_code=413)
    # Reject by encoded length first so oversized input is never decoded.
    if len(payload) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
        raise too_large
    try:
        image_bytes = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidImageError("Image data is not valid base64.") from exc
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise too_large

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(image_bytes)) as image:
                detected = _FORMAT_TO_MIME.get((image.format or "").upper())
                image.verify()
    except Exception as exc:
        raise InvalidImageError("Image data could not be decoded.") from exc
    if detected != mime:
        raise InvalidImageError("Declared image type does not match the image data.")

    return mime, payload
