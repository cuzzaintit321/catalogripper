# Architecture

CatalogRipper is a self-hosted, single-user catalog extraction and export review application built with Flask, BeautifulSoup, Requests, and SQLite.

## System Overview

```mermaid
flowchart TD
    Browser["Operator Browser (127.0.0.1:8135)"] -->|"HTTP + CSRF + Same-Origin"| Gunicorn["Gunicorn (1 worker, 8 gthreads)"]
    Gunicorn --> FlaskApp["Flask App (app.py)"]
    FlaskApp -->|"Read / Filter / Export"| SQLite[("SQLite (WAL + busy_timeout)")]
    FlaskApp -->|"Start / Stop Scan"| Worker["Background Crawl Thread"]
    Worker -->|"SafeHTTPAdapter (DNS Pinning + Robots)"| Storefront["Authorized Storefront"]
    Worker -->|"Parse HTML"| Adapters["Extractors & Adapters (adapters.py)"]
    Adapters -->|"Normalized Records"| SQLite
    FlaskApp -->|"Readiness Rules"| Readiness["Readiness Checks (readiness.py)"]
    FlaskApp -->|"Pin Batching & Sanitization"| Pins["Pinterest Pin Builder (pins.py)"]
    CLI["Offline CLI (restore_catalog.py)"] -->|"Historical CSV"| SQLite
```

## Crawl & SSRF Validation Flow

```mermaid
sequenceDiagram
    participant UI as Operator UI
    participant App as Flask Route (/scan)
    participant Thread as Crawl Thread
    participant Adapter as SafeHTTPAdapter
    participant DB as SQLite (WAL)

    UI->>App: POST /scan (url, limit, permission, csrf_token)
    App->>App: Validate CSRF, Origin, port (80/443), host/IP blocklist
    App->>Thread: Acquire scan lock & spawn daemon thread
    App-->>UI: 302 Redirect /
    Thread->>DB: Check crawl_checkpoint cooldown
    Thread->>Adapter: GET /robots.txt
    Adapter->>Adapter: Single getaddrinfo + public IP verification
    Adapter-->>Thread: Robots rules & crawl-delay
    loop Queue & Page Budget
        Thread->>Adapter: GET storefront page (allow_redirects=False)
        Adapter-->>Thread: Validated text/html response
        Thread->>Thread: extract() via JSON-LD / Dashery / Shopify / Microdata / OG
        Thread->>DB: BEGIN IMMEDIATE + upsert up to 5,000 products/host
    end
    Thread->>Thread: Release scan lock in finally
```

## Concurrency Model

- **Single Worker Requirement**: `Dockerfile` runs Gunicorn with `--workers 1 --worker-class gthread --threads 8`. Background crawl coordination (`lock`, `stop`, `state`) resides in process memory so status polling (`/status.json`), stop signals (`/stop`), and `/availability` lock checks remain consistent across all HTTP threads.
- **SQLite Concurrency**: Connections are managed by `get_db()` with `PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=5000`, and guaranteed connection closure on context exit. Dashboard reads run concurrently with crawler writes without `database is locked` errors.

## Data Model

- `products`:
  - `id` (`TEXT PRIMARY KEY`): First 24 hex characters of SHA-256 over `canonical_url | (sku or title)`.
  - `url`, `title`, `description`, `image`, `price`, `currency`, `availability`, `brand`, `sku`, `source`.
  - Indexed on `url` (`idx_products_url`) and `source` (`idx_products_source`).
- `crawl_checkpoint`:
  - `url` (`TEXT PRIMARY KEY`), `next_url`, `pages`, `cooldown`.
  - Stores Dashery listing pagination progress and host-wide `429` cooldown timestamps.

## Module Responsibilities

- [`app.py`](../app.py): Flask routes, CSRF/CSP/security headers, SSRF DNS-pinning adapter, crawler scheduler, SQLite management, and CSV/XML/ZIP exporters.
- [`adapters.py`](../adapters.py): Offline HTML extractors for Shopify embedded JSON, Schema.org microdata, and Dashery product/card/pagination markup.
- [`pins.py`](../pins.py): Organic Pinterest Pin batching, 100-character unique title generation, error-report retry filtering, and CSV formula sanitization (`sanitize_csv_cell`).
- [`readiness.py`](../readiness.py): Separation of organic Pin metadata readiness (`pin_issues`) from retail feed readiness (`issues`) and availability normalization (`stock_value`).
- [`restore_catalog.py`](../restore_catalog.py): Offline CLI importer for owner-provided historical Dashery CSV exports.
