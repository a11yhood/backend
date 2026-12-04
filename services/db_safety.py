"""Refuse to run in test mode against a database that is not a known test project.

TEST_MODE accepts dev tokens and skips real sign-in checks, so it must never run
against a production database. The server checks this at startup, but tests,
scripts and `TestClient(app)` never run that startup step. This check runs when
the database client is created, so every entry point is covered.
"""

from urllib.parse import urlparse


def project_ref_from_url(url: str | None) -> str | None:
    """Return the project ref of a `<ref>.supabase.co` URL, or None for any other host."""
    if not url:
        return None
    candidate = url if "://" in url else f"https://{url}"
    host = (urlparse(candidate).hostname or "").lower()
    ref, _, domain = host.partition(".")
    if domain != "supabase.co" or not ref:
        return None
    return ref


def allowed_test_project_refs(settings) -> list[str]:
    raw = getattr(settings, "ALLOWED_TEST_PROJECT_REFS", "") or ""
    return [ref.strip() for ref in raw.split(",") if ref.strip()]


def assert_test_mode_database_allowed(settings) -> None:
    """Raise PermissionError if TEST_MODE is on and the database is not allowlisted.

    An empty allowlist refuses every database. Does nothing when TEST_MODE is off.
    """
    if not getattr(settings, "TEST_MODE", False):
        return

    ref = project_ref_from_url(getattr(settings, "SUPABASE_URL", None))
    allowed = allowed_test_project_refs(settings)
    if ref and ref in allowed:
        return

    raise PermissionError(
        "Refusing to connect: TEST_MODE is on but the Supabase project "
        f"'{ref or 'unknown'}' is not on the test allowlist {allowed}.\n"
        "TEST_MODE must never run against production. Run with ENV_FILE=.env.test, "
        "or add the test project's ref to ALLOWED_TEST_PROJECT_REFS."
    )
