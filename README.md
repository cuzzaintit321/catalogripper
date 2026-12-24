![CatalogRipper](assets/catalogripper-cover.png)

# CatalogRipper

[![CI](https://github.com/cuzzaintit321/catalogripper/actions/workflows/ci.yml/badge.svg)](https://github.com/cuzzaintit321/catalogripper/actions/workflows/ci.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)
![Flask 3.1+](https://img.shields.io/badge/flask-3.1%2B-000000?logo=flask)
![Docker Hardened](https://img.shields.io/badge/docker-non--root%20%7C%20read--only-2496ED?logo=docker&logoColor=white)

General-purpose, self-hosted catalog extraction, readiness validation, and multi-channel export review workspace (successor to Untucked Catalog Sync). CatalogRipper discovers same-host pages through XML sitemaps and links, extracts structured product metadata (JSON-LD, Shopify embedded JSON, microdata, Dashery, and Open Graph), persists records in SQLite, and produces review-ready CSV, RSS XML, and organic Pinterest Bulk Pin packages.

> **Important Scope & Safety Notice**
>
> - Designed for **local, trusted single-user operation only** (`127.0.0.1:8135`). Do not expose directly to the public internet.
> - Crawl **only** storefronts you own or have explicit authorization to crawl.
> - Honors `robots.txt` rules, enforces conservative sequential delays (`10s` default), stops on `401`/`403`/`429` or challenge pages, and does not bypass bot protections or render JavaScript.
> - Extracted prices, stock, variants, and images require human verification before publishing; exports are review drafts, not pre-approved merchant feeds.

## Key Capabilities

- **Multi-Source Extraction (`app.py`, `adapters.py`)**: Parses Schema.org `Product` JSON-LD (excluding `AggregateOffer` ranges and preserving distinct variant offers), Shopify embedded Liquid product JSON, HTML microdata, Open Graph product metadata, and Dashery listing/detail pages.
- **Interactive Review Workspace**: Dark responsive gallery/list dashboard with live scan status polling, search, platform/stock filtering, sorting, pagination, and per-product inspection.
- **Readiness & Health Diagnostics (`readiness.py`)**: Separates organic Pinterest Pin readiness from retail shopping catalog completeness and supports confirmed storefront-wide `made_to_order` availability updates.
- **Multi-Channel Review Exports (`app.py`, `pins.py`)**:
  - `GET /export.csv` — Full catalog review CSV.
  - `GET /export.xml` — Draft Google Merchant RSS 2.0 XML feed.
  - `GET /meta.csv` & `GET /pinterest.csv` — Draft Meta and Pinterest retail catalog CSVs.
  - `GET /validation.csv` — Per-record Pin and shopping metadata readiness audit.
  - `GET/POST /pinterest-pins` — Batched organic Pinterest Bulk Pin CSV/ZIP generator (<= 200 rows per file, unique <= 100-char titles) and failed-row error report retry processor.
- **Offline Historical Recovery (`restore_catalog.py`)**: Imports owner-provided historical Dashery CSV records into SQLite without network access while preserving newer live records.

## Quick Start (Docker Compose)

1. Optional: copy `.env.example` to `.env` if customizing settings.
2. Start the hardened container bound strictly to localhost:

```bash
docker compose up --build
```

3. Open [http://127.0.0.1:8135](http://127.0.0.1:8135).

> **Note on bind-mount permissions**: The hardened container runs as non-root `appuser` (`UID 10001`). Ensure `./data` is writable by `10001` when mounting a host directory, or use a Docker named volume.

## Local Python Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
python -m flask --app app run --host 127.0.0.1 --port 8000
```

For production WSGI serving (single process with threaded workers to preserve in-memory scan state):

```bash
gunicorn --bind 127.0.0.1:8000 --workers 1 --worker-class gthread --threads 8 --timeout 120 app:app
```

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `DB` | `data/catalog.db` | Path to SQLite database file (created with `WAL` mode and `busy_timeout=5000`). |
| `SECRET_KEY` | Ephemeral CSPRNG bytes | Flask session signing key for CSRF tokens. Set a stable random secret if sessions should survive restarts. |
| `SESSION_COOKIE_SECURE` | `false` | Set `true` only when terminating HTTPS in front of the app. |
| `MAX_CONTENT_LENGTH` | `6291456` | Maximum HTTP request / CSV upload size in bytes (`6 MiB`). |
| `LOG_LEVEL` | `INFO` | Application log verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

## Routes & API Endpoints

| Method & Path | Purpose |
| --- | --- |
| `GET /` | Main dashboard with search, platform/stock filters, sorting, and pagination. |
| `GET /healthz` | Liveness and SQLite database readiness probe (`200 ok` / `503 degraded`). |
| `GET /status.json` | JSON snapshot of current crawl status, page count, and product count. |
| `GET /product/<id>` | Detailed single-record metadata and readiness inspection view. |
| `POST /scan` | Validate target URL/permission/CSRF and start a background storefront crawl. |
| `POST /stop` | Signal the active crawl thread to stop cleanly (CSRF-protected). |
| `POST /availability` | Confirmed storefront-wide update of unknown availability to `made_to_order`. |
| `GET /export.csv` | Download all records as a formula-safe CSV. |
| `GET /export.xml` | Download shopping-ready records as a draft Google RSS 2.0 XML feed. |
| `GET /validation.csv` | Download Pin and shopping metadata validation diagnostics. |
| `GET /meta.csv`, `GET /pinterest.csv` | Download shopping-ready Meta or Pinterest draft catalog CSVs. |
| `GET`, `POST /pinterest-pins` | Generate organic Pinterest Bulk Pin CSV/ZIP batches or retry failed report rows. |

## Architecture & Security Safeguards

- See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for system diagrams, database schema, and concurrency design.
- See [SECURITY.md](SECURITY.md) for the full threat model and implemented controls (per-session CSRF + `Origin` validation, strict CSP, SSRF DNS pinning, non-public IP/marketplace blocking, CSV formula neutralization, and read-only non-root container configuration).
- Crawl limits: max `5,000` products per host, max `15,000` HTTP requests per scan, `12`-hour runtime budget, one active scan at a time, and persistent `429` cooldown checkpoints.

## Development & Verification

```bash
ruff check .
bandit -r . -x ./tests
pip-audit -r requirements.txt
python -m unittest discover -s tests -v
docker compose config -q
```

All tests use synthetic HTML/JSON fixtures and mocked DNS/HTTP responses; no live storefront is contacted during CI. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md) for details.

## Commercial Licensing

Original proprietary material is reserved to Jason Paul Edwards. Commercial use, redistribution, resale, and white-label licensing require prior written authorization and agreed licensing fees, except where existing licenses, applicable law, or GitHub terms permit otherwise. Third-party materials retain their respective licenses.

For pricing and licensing inquiries, visit [jasonpauledwards.com](https://jasonpauledwards.com/). See [LICENSE](LICENSE) for applicable terms.
