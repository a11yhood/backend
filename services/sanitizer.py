"""Content sanitization to prevent XSS attacks.

Uses nh3 (Python bindings for Mozilla's ammonia HTML sanitizer) to sanitize HTML
content while preserving safe formatting.
All user-generated content should be sanitized before storage.
"""

import re
from urllib.parse import urlparse

import nh3

# Allowed HTML tags for markdown rendering
# These are safe tags that won't execute scripts
ALLOWED_TAGS: set[str] = {
    "p",
    "br",
    "strong",
    "em",
    "u",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "blockquote",
    "code",
    "pre",
    "ul",
    "ol",
    "li",
    "a",
    "img",
}

# Allowed attributes for each tag
ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "a": {"href", "title"},
    "img": {"src", "alt", "title"},
    "code": {"class"},  # For syntax highlighting
}

# Allowed URL schemes
ALLOWED_PROTOCOLS: set[str] = {"http", "https", "mailto"}


def sanitize_html(content: str | None) -> str | None:
    """Sanitize HTML content to prevent XSS attacks.

    Removes dangerous tags and attributes while preserving safe formatting.
    Use for content that should allow some HTML (discussions, blog posts).

    Args:
        content: HTML content to sanitize

    Returns:
        Sanitized HTML content safe for rendering
    """
    if not content:
        return content

    return nh3.clean(
        content,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=ALLOWED_PROTOCOLS,
        link_rel="noopener noreferrer",
    )


def sanitize_text(content: str | None) -> str | None:
    """Sanitize plain text content (strip all HTML).

    Removes all HTML tags and returns plain text only.
    Use for fields that should never contain HTML (names, titles).

    Args:
        content: Text content that may contain HTML

    Returns:
        Plain text with all HTML removed
    """
    if not content:
        return content

    return nh3.clean(content, tags=set())


def sanitize_url(url: str | None) -> str | None:
    """Sanitize URL to prevent javascript: and data: URIs.

    Args:
        url: URL to sanitize

    Returns:
        Sanitized URL or None if invalid
    """
    if not url:
        return url

    # Browsers ignore tabs, newlines and other control characters inside a scheme,
    # so `java\tscript:` must be treated as `javascript:`.
    url = "".join(char for char in url if ord(char) > 31 and ord(char) != 127).strip()
    if not url:
        return None

    # A bare address like `example.com/page` is read as https.
    # `example.com:8080/page` (host with a port) counts as bare too.
    first_part = url.split("/")[0]
    is_host_port = re.fullmatch(r"[^:@\s]+:\d{1,5}", first_part) is not None
    if "://" not in url and not url.startswith(("/", "\\")) and (":" not in first_part or is_host_port):
        url = f"https://{url}"

    try:
        parsed = urlparse(url)
    except ValueError:
        return None

    # Only web addresses with a host are allowed (no javascript:, data:, file:, ...).
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None

    return url
