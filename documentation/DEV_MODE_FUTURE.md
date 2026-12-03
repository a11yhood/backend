# Dev Mode Future Backlog

This document tracks follow-up ideas for dev-mode quality of life and safety.
All items must remain gated behind `TEST_MODE=true`.

## Already Implemented

- X-Dev-Role header for role switching
- Auto-create/fetch test users by role
- Dev row-limit checks (40/table target)
- Dev reset endpoint
- Dev stats endpoints
- Scheduled scrapers disabled in dev
- Scraper run cap in test mode (`TEST_SCRAPER_LIMIT=5`)

## High Priority

1. Nightly reset + reseed job
	- Single scheduler job in dev mode only
	- Runs at fixed UTC time
	- Performs reset + seed in one operation

2. Enforce row limit on writes
	- Block inserts/updates once table reaches limit
	- Return clear 4xx error with remediation guidance

3. One-command reseed endpoint
	- `POST /api/dev/reseed`
	- Optionally support `minimal` and `full` seed levels

4. Safer reset guardrails
	- Require explicit confirmation header/body value
	- Add dry-run mode showing rows that would be deleted

## Medium Priority

1. Dev request logging
	- Log method/path/status/latency/user-role
	- Redact secrets and tokens

2. Mock external integrations
	- Toggle for GitHub/Thingiverse/Ravelry mocks
	- Fixture-backed responses for deterministic tests

3. Fake OAuth shortcut
	- Dev-only sign-in helper endpoint
	- Skip provider round-trips for local workflows

4. Reset audit trail
	- Record who triggered reset/reseed and when
	- Keep short in-memory or DB-backed history

## Low Priority

1. Runtime feature flags dashboard
2. Failure injection (simulated 4xx/5xx/timeouts)
3. Query profiling summary endpoint
4. Dev email preview sink
5. Perf budget warnings on slow endpoints

## Suggested Roadmap

### Sprint 1

- Nightly reset + reseed job
- Write-time row-limit enforcement
- Confirmation + dry-run for reset

### Sprint 2

- Reseed endpoint variants (`minimal` / `full`)
- Dev request logging with redaction
- Reset/reseed audit trail

### Sprint 3

- Mock external integrations
- Fake OAuth shortcut
- Optional profiling/perf extras

## Constraints

- Never expose dev endpoints outside `TEST_MODE=true`
- Never trust client role claims in production mode
- Keep reset/reseed actions admin-only
- Keep destructive actions explicit and auditable

