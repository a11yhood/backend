# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses tag-based [Semantic Versioning](https://semver.org/) (see
`README.md`'s "Developer Release Workflow" for how app (`vX.Y.Z`) and DB
(`db-vX.Y.Z`) tags are cut).

This file starts from the change below; prior history is not backfilled.

## [Unreleased]

## [0.6.12] - 2026-12-06

### Added

- Users can ask for a product to be added to a collection they cannot edit. `POST /api/requests/` accepts a new request type, `collection-add-product`, with a `collection_id` and a `product_id`. The collection's owner, any of its editors, an admin or a moderator can approve or reject it; approving adds the product and does not make the requester an editor. A request is refused if the requester can already edit the collection, the product is already in it, the collection is private and not visible to the requester, or an identical request is already pending. **Requires migration `20261206_add_collection_add_product_request_type.sql`, applied before this release is deployed.**

### Changed

- `GET /api/requests/` also returns, for non-admins, the pending requests they can review for collections they own or edit. Owners see editor and add-product requests; editors see add-product requests only, because only owners can manage editors.

### Security

- The backend refuses to open a database connection in `TEST_MODE` unless the Supabase project is listed in `ALLOWED_TEST_PROJECT_REFS`, from every entry point (server, tests and scripts), not only at server startup. CI now needs the repository variable `TEST_PROJECT_REF` (the test project's ref).

## [0.6.11] - 2026-12-03

### Added

- `GET /api/scrapers/available` (admins and moderators) lists the scrapers the backend can run, how each authenticates (`requires_oauth`, `oauth_optional`) and whether it is currently authorized (`is_authorized`, never the token). Scrapers are now defined once in `services/scraper_registry.py`; the trigger and cron endpoints read from it.

### Changed

- `POST /api/scrapers/oauth/{platform}/callback` no longer accepts the authorization code as a `code` query parameter; send it as `{"code": "..."}` in the JSON body. Requires frontend 0.6.6 or later.

## [0.6.10] - 2026-12-02

### Security

- `GET /api/scrapers/logs`, `GET /api/scraping-logs` and `GET /api/scrapers/schedule` now require an admin or moderator. The schedule endpoint no longer returns raw error text.
- Image upload reads at most one byte past the 2 MB limit instead of buffering the whole file. The `413` response no longer includes `actual_bytes`.
- Profile websites and avatar addresses must be http(s) web addresses. Control characters hidden in a scheme (`java\tscript:`) are caught.
- Error responses no longer include database, authentication or OAuth provider error text; the details are logged instead.
- `POST /api/scrapers/oauth/{platform}/callback` takes the authorization code in a JSON body (`{"code": "..."}`). The `code` query parameter still works for older clients and will be removed later.
- Deploy workflow passes the Vercel token through the environment, and `apply-migrations.sh` passes migration filenames to SQL as variables.

## [0.6.9] - 2026-12-02

### Security

- Tightened access checks. `GET /api/users/{identifier}` returns email and preferences only to the user themselves and admins. `GET /api/activities` requires sign-in and shows regular users only their own activities. `GET /api/products/tags?include_banned=true` checks the caller's role before reading anything. Reviewing a request now works only once while it is pending (`409` otherwise), and only admins can review admin and moderator role requests.
- Product search terms are quoted before they reach the database filter, so punctuation in a search no longer changes the query.
- `GET /api/images/{id}` redirects only to http(s) addresses; anything else returns `404`.
- `POST /api/scrapers/load-url` requires sign-in and is rate limited (20 per minute per address), and only addresses on GitHub, Ravelry and Thingiverse themselves are recognized.
- Scheduler and dev-test secrets are compared in constant time.
- New migration `20261202_tighten_rls_policies.sql` removes policies that were broader than the backend needs. Apply it after release with `pixi run apply-migrations-prod`.

## [0.6.8] - 2026-12-02

### Security

- Tightened handling of stored OAuth credentials. `GET /api/scrapers/oauth/{platform}/config` now returns connection status only (`has_client_secret`, `has_access_token`, `has_refresh_token`, `is_authorized`) in place of secret and token values. Release together with the matching frontend.

## [0.6.7] - 2026-11-30

### Changed

- A product-ownership request is approved at once when the product has no creator, has no editors and is not banned, so scraped products can be claimed.
- Only admins and moderators can delete a product that has no creator.

## [0.6.6] - 2026-11-30

### Security

- Tightened permission checks when a submitted product already exists. Users without edit access get `409`.
- Hardened image validation and serving. Product create and update no longer accept inline `data:` images; use `POST /api/images/upload`. Inline blog images must be JPEG, PNG, WebP or GIF.

## [0.6.5] - 2026-11-28

### Fixed

- Sorting products by **Updated** lists products with no update date last, in both directions.

### Security

- Upgraded dependencies with open security alerts: `pillow`, `certifi`, `oauthlib`, `pyjwt`, `soupsieve`, `urllib3` and `multidict`.

### Changed

- Routine dependency updates, including FastAPI, Pydantic, SQLAlchemy and the Supabase client.

## [0.6.4] - 2026-11-26

### Security

- **Creating an account requires sign-in.** Outside test mode, `PUT`/`POST /api/users/{identifier}` returns `401` without a signed-in caller and `403` when creating a row for another user id. A new account's email comes from the sign-in provider; an email in the request body is ignored on creation.

## [0.6.3] - 2026-11-26

### Added

- **Account moderation (admin only).** `POST /api/users/{username}/ban` suspends or reinstates an account, and `DELETE /api/users/{username}` permanently deletes one. A suspended account gets `403` on authenticated requests. Needs `20261116_users_banned_and_rpc_hardening.sql`.

### Security

- **Tighter database permissions.** Migration `20261126_user_insert_policy_and_default_function_grants.sql` restricts which user rows a client can insert directly and stops new database functions from being executable by default. Apply after `20261116_users_banned_and_rpc_hardening.sql` with `pixi run apply-migrations` (test) / `apply-migrations-prod`.

## [0.6.2] - 2026-11-01

### Added

- **`/health` and `/` report the deployed version, and `/health` the commit.** `vercel-deploy.yml` now passes `APP_VERSION` (the release tag without its `v`, or `dev-<sha>` for a manual run from a branch) and `GIT_SHA` to the production deployment as runtime variables. `/health` returns `version` and, when `GIT_SHA`, `COMMIT_SHA` or `VERCEL_GIT_COMMIT_SHA` is set, `git_sha`, so a deploy can be checked against a release. Without `APP_VERSION` (local, tests) the version is `dev`; it replaces the hardcoded `1.0.0`.

### Fixed

- **`GET /api/products/sources` no longer pages through every product in production.** The `get_product_source_counts()` function it calls was recorded as applied (via `20260116_performance_optimizations.sql`) but never existed in production, so each request logged an error and fell back to reading all products 1000 rows at a time. New migration `20261101_add_get_product_source_counts.sql` creates just that function (the rest of the January file is unchanged; `get_product_types` stays dropped). Apply with `pixi run apply-migrations-prod`.

## [0.6.1] - 2026-11-01

### Added

- **`CORS_ORIGIN_REGEX` setting.** Optional regex (matched against the whole origin) that is allowed in addition to the exact `CORS_ORIGINS` list, so every Vercel preview deployment of the frontend (whose hostname changes per deploy) can call the test backend. Unset by default; leave it unset in production. An invalid pattern is logged and ignored.

### Changed

- **Cheaper `computed_rating` maintenance (issue #65, #47).** New migration `20261013_batch_computed_rating_triggers.sql` replaces the row-level `trg_rating_update_computed_rating` trigger with three statement-level triggers (insert/update/delete) that refresh all affected products in one set-based `UPDATE`, locking products in id order and skipping unchanged values. A bulk rating write no longer runs one `UPDATE products` (plus extra queries) per rating, which removes the lock queueing behind the freezes reported in #65. The `BEFORE INSERT` product trigger now uses `NEW.source_rating` directly instead of re-reading a row that does not exist yet. Adds `idx_ratings_created_at` for the unfiltered `GET /api/ratings` ordering. `computed_rating` values are unchanged. Apply with `pixi run apply-migrations` (test) / `apply-migrations-prod`.
- **Faster blog post list.** `GET /api/blog-posts` now resolves header-image metadata for a page of posts in one batched query instead of one per post. It shares `resolve_image_metadata_batch` with the product list, which replaces the earlier alt-text-only helper. A failed batch lookup still degrades to "no image" but is now logged as a warning.
- **Faster `GET /api/products` (product list paging, frontend issue #441).** Image alt text for a page of products is now fetched in one query instead of one per product. The editor, tag and image-alt lookups for a page run concurrently rather than one after another. The canonical source names are served from a short-lived in-process cache (60 s TTL) instead of being re-read from `supported_sources` on every request; the cache is cleared when a source is created, updated, deleted or approved from a request, and after `/api/dev/reset`. Response shape is unchanged. Each worker/instance keeps its own cache, so a change made directly in the database (outside the API) can take up to a minute to show up.
- **Collection write endpoints now require the collection's/product's UUID `id`, not a slug** (issue #197). `PUT /api/collections/{id}`, `DELETE /api/collections/{id}`, add/remove editor, and add/remove product (single and bulk) all reject a slug with `404`. A collection's slug is regenerated whenever its name changes, so a stale slug can be reassigned to a different collection — accepting it on a write risked silently retargeting the wrong resource. Reads (`GET`) are unaffected and still accept either a slug or a UUID id.
- Documented the read-vs-write identifier contract explicitly in `documentation/API_REFERENCE.md`, including a deprecation notice: `product_ids` in collection responses is deprecated for building external-client routes/links (prefer `product_slugs`), though it remains the correct value for writes. Nothing is removed yet — see [#287](https://github.com/a11yhood/backend/issues/287), which tracks eventual `product_ids` removal.

### Added

- Tests for the supported-sources cache (cache hit, invalidation, TTL expiry, failed reads never cached, callers can't mutate the cached list) and for the batched image-alt lookup.
- Regression tests confirming `product_slugs` stays index-aligned with `product_ids`, including when a slug can't be resolved (`None` in place, not dropped or reordered).
- Regression tests confirming every collection write endpoint rejects a slug identifier.

### Removed

- **All Docker and GitLab CI tooling.** Production is deployed to Vercel only, and Vercel builds PRs through its own GitHub integration, so these are gone: the `Build and Push Docker Image` workflow (`.github/workflows/docker-build.yml`, which also published to `ghcr.io/a11yhood/backend` on `v*` tags), the `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.gitlab-ci.yml`, the `start-dev.sh`, `start-prod.sh` and `test-prod-image.sh` scripts (and their shared `scripts/lib/backend-common.sh`), and the `dev-seed`, `dev-reset`, `dev-stop`, `prod`, `prod-stop` and `test-prod-image` pixi tasks. The Docker setup docs (`DOCKER_SETUP.md`, `README.Docker.md`, `GITHUB_TO_GITLAB_CI_DEPLOY.md`) are removed and the README, `PIXI_TASKS.md`, `LOCAL_TESTING.md`, `seed_scripts/README.md` and release checklist are updated.

### Changed (local development)

- `pixi run dev` now runs the backend locally with uvicorn (auto-reload, HTTPS on `https://localhost:8443`, `.env.test`) instead of starting a Docker container on port 8002. `scripts/seed.sh` no longer has a Docker mode (`--in-docker` is gone); `pixi run seed` runs the seeds with the local Python venv. `scripts/db-export/verify_restore_local.sh` still uses a throwaway Postgres container to verify database exports.
