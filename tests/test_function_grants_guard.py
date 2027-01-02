"""Guard tests ensuring public-schema SQL functions don't silently gain anon/authenticated EXECUTE grants (#329)."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

# Functions in schema `public` intentionally callable by `anon` / `authenticated`.
# Adding a function here requires explicit security review.
ALLOWED_PUBLIC_FUNCTIONS: set[str] = {
    "get_product_source_counts",
    "get_product_tags_filtered",
    "is_admin",
}

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
HARDENING_CUTOFF = "20261116_users_banned_and_rpc_hardening.sql"

GRANT_EXECUTE_RE = re.compile(
    r"GRANT\s+EXECUTE\s+ON\s+FUNCTION\s+(?:public\.)?([a-zA-Z0-9_]+)\s*\([^)]*\)\s+TO\s+([^;]+);",
    re.IGNORECASE | re.DOTALL,
)


def _get_db_url() -> str | None:
    for key in ("SUPABASE_DB_URL", "DATABASE_URL", "TEST_DATABASE_URL"):
        val = (os.getenv(key) or "").strip()
        if val:
            return val
    return None


@pytest.mark.unit
def test_migrations_do_not_grant_execute_to_non_allowlisted_public_functions():
    """Post-hardening migrations must not grant EXECUTE to anon/authenticated/PUBLIC for unlisted functions."""
    assert (MIGRATIONS_DIR / "20261126_user_insert_policy_and_default_function_grants.sql").exists()

    violations: list[str] = []
    for sql_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
        if sql_file.name <= HARDENING_CUTOFF:
            continue
        sql = sql_file.read_text()
        for match in GRANT_EXECUTE_RE.finditer(sql):
            func_name = match.group(1)
            grantees = {g.strip().lower() for g in match.group(2).split(",")}
            exposed_roles = grantees & {"public", "anon", "authenticated"}
            if exposed_roles and func_name not in ALLOWED_PUBLIC_FUNCTIONS:
                violations.append(
                    f"{sql_file.name}: {func_name} granted EXECUTE to {sorted(exposed_roles)}"
                )

    assert not violations, (
        "Unexpected EXECUTE grant(s) to public API roles:\n" + "\n".join(violations)
    )


@pytest.mark.integration
def test_live_db_public_functions_execute_grants_match_allowlist():
    """Fail if any function in schema `public` is executable by `anon` or `authenticated` outside the allowlist."""
    db_url = _get_db_url()
    if not db_url:
        pytest.skip("Requires SUPABASE_DB_URL / DATABASE_URL / TEST_DATABASE_URL")
    if not shutil.which("psql"):
        pytest.skip("Requires psql on PATH")

    query = """
    SELECT DISTINCT p.proname, r.rolname
    FROM pg_proc p
    JOIN pg_namespace n ON n.oid = p.pronamespace
    CROSS JOIN (VALUES ('anon'), ('authenticated')) AS r(rolname)
    WHERE n.nspname = 'public'
      AND p.prokind = 'f'
      AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r.rolname)
      AND has_function_privilege(r.rolname, p.oid, 'EXECUTE')
    ORDER BY p.proname, r.rolname;
    """

    proc = subprocess.run(
        ["psql", db_url, "-At", "-F", "|", "-c", query],
        capture_output=True,
        text=True,
        check=True,
    )

    unexpected: list[str] = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        func_name, role_name = line.split("|", 1)
        if func_name not in ALLOWED_PUBLIC_FUNCTIONS:
            unexpected.append(f"public.{func_name} executable by {role_name}")

    assert not unexpected, (
        "Non-allowlisted public functions executable by anon/authenticated:\n"
        + "\n".join(unexpected)
    )
