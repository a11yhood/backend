"""Unit tests for HTML/text/URL sanitization with nh3 (#286)."""

import pytest

from services.sanitizer import sanitize_html, sanitize_text, sanitize_url


@pytest.mark.unit
def test_sanitize_html_preserves_safe_formatting_and_links():
    html = '<p>Hello <strong>world</strong>! <a href="https://a11yhood.org" title="Home">Link</a></p>'
    cleaned = sanitize_html(html)
    assert cleaned is not None
    assert "<p>Hello <strong>world</strong>!" in cleaned
    assert 'href="https://a11yhood.org"' in cleaned
    assert 'title="Home"' in cleaned


@pytest.mark.unit
def test_sanitize_html_strips_scripts_event_handlers_and_bad_schemes():
    xss = (
        '<script>alert("xss")</script>'
        '<img src="https://example.com/a.png" alt="ok" onerror="alert(1)">'
        '<a href="javascript:alert(2)">click</a>'
        '<iframe src="https://evil.example"></iframe>'
    )
    cleaned = sanitize_html(xss)
    assert cleaned is not None
    assert "<script" not in cleaned
    assert "alert(" not in cleaned
    assert "onerror" not in cleaned
    assert "javascript:" not in cleaned
    assert "<iframe" not in cleaned
    assert 'src="https://example.com/a.png"' in cleaned
    assert 'alt="ok"' in cleaned


@pytest.mark.unit
def test_sanitize_html_preserves_code_class_and_strips_other_attributes():
    html = '<pre><code class="language-python" onclick="evil()">x = 1</code></pre>'
    cleaned = sanitize_html(html)
    assert cleaned == '<pre><code class="language-python">x = 1</code></pre>'


@pytest.mark.unit
def test_sanitize_html_handles_none_and_empty():
    assert sanitize_html(None) is None
    assert sanitize_html("") == ""


@pytest.mark.unit
def test_sanitize_text_strips_all_html():
    assert sanitize_text("<b>Hello</b> <script>alert(1)</script>world") == "Hello world"
    assert sanitize_text(None) is None
    assert sanitize_text("") == ""


@pytest.mark.unit
def test_sanitize_url_blocks_javascript_and_accepts_https():
    assert sanitize_url("https://a11yhood.org/path") == "https://a11yhood.org/path"
    assert sanitize_url("javascript:alert(1)") is None
    assert sanitize_url("java\tscript:alert(1)") is None
    assert sanitize_url("data:text/html,<script>alert(1)</script>") is None
