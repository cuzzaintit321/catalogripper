# Changelog

All notable changes to CatalogRipper are documented in this file.

## [Unreleased] — Production Hardening

### Security
- Added per-session CSRF token verification and `Origin` / `Referer` / `Sec-Fetch-Site` enforcement on all `POST` endpoints (`/scan`, `/stop`, `/availability`, `/pinterest-pins`).
- Added strict HTTP security headers and `Content-Security-Policy` (removing inline styles from templates).
- Hardened SSRF protections with `SafeHTTPAdapter` per-connection DNS pinning, proxy blocking, IPv4-mapped IPv6/CGNAT rejection, synchronous `/scan` target validation, and `Content-Type` filtering.
- Refactored dashboard filtering/sorting queries to static parameterized SQL and RSS XML generation to control-char-safe escaping (resolving Bandit `B608` and `B405` cleanly).
- Extended CSV formula-injection neutralization (`=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, and leading-whitespace formulas) to `pins.retry_report` and shared `sanitize_csv_cell`.
- Added explicit error handlers (`400`, `403`, `404`, `409`, `413`, `500`), upload error handling (`UnicodeDecodeError`, `csv.Error`), and `MAX_CONTENT_LENGTH` enforcement.

### Reliability & Infrastructure
- Fixed SQLite connection leaks with `get_db()` context manager and added `WAL` mode, `busy_timeout=5000`, `foreign_keys=ON`, and URL/source indexes.
- Guaranteed crawler `lock` release on all early/error paths, added `_state_lock` for thread-safe status reads, and added `SIGTERM`/`SIGINT` graceful shutdown.
- Added `/healthz` endpoint for application and SQLite readiness checks.
- Upgraded `Dockerfile` to non-root `appuser`, Gunicorn WSGI (`1` worker, `8` gthreads), `HEALTHCHECK`, and `.dockerignore`.
- Hardened `compose.yaml` with `read_only: true`, `/tmp` `noexec,nosuid` tmpfs, resource/PID limits, and container healthcheck.
- Added `.env.example`, `requirements-dev.txt`, `pyproject.toml`, expanded CI checks (`ruff`, `bandit`, `pip-audit`, container smoke test), and comprehensive unit/security test suites.

## [2.12]
- Added confirmed storefront-wide update of unknown availability to `made_to_order`, mapped to `in_stock` in shopping exports while preserving known stock and rescans.

## [2.11]
- Added unique title deduplication across Pinterest Pin export batches (<= 100 chars) and error report retry export clearing publish dates.

## [2.10]
- Recognized TeePublic merchandise renders (`i_m`) under `derived/production/designs/` as valid merchandise mockups.

## [2.9]
- Separated Pinterest Pin metadata readiness from shopping metadata checks in UI and `validation.csv`.

## [2.8]
- Added organic Pinterest Bulk Pins CSV/ZIP exporter (`/pinterest-pins`).

## [2.7]
- Added SQLite pagination checkpoints (`crawl_checkpoint`) and host-wide `429` cooldown enforcement.

## [2.6]
- Added offline `restore_catalog.py` historical CSV importer.

## [2.5]
- Added Dashery listing-first extraction mode with explicit next-page pagination and 10-second default request spacing.

## [2.4]
- Enforced Dashery front merchandise mockup and explicit page price requirements.

## [2.1]
- Added responsive dark dashboard, gallery/list views, filtering, sorting, pagination, and product inspection page.

## [2.0]
- Added heuristic platform detection (Shopify, WooCommerce, Magento, BigCommerce, Dashery), Shopify embedded Liquid variants, microdata, and draft Meta/Pinterest CSV exports.

## [1.2]
- Added crawl safeguards: 5,000 product limit per host, 15,000 request budget, 12-hour timeout, robots.txt enforcement, marketplace blocklist, and `401`/`403`/`429` stop rules.
