# Security Policy

## Supported Versions

| Version | Supported |
| --- | --- |
| 2.12.x (and `main`) | Yes |
| < 2.12 | No |

## Deployment Model & Trust Boundary

CatalogRipper is designed for **local, trusted single-user operation** (bound by default to `127.0.0.1:8135`). Do **not** expose the application directly to the public internet without strong network access controls and authentication.

Only scan storefronts that you own or have explicit authorization to crawl.

## Implemented Security Controls

- **SSRF Defense & DNS Rebinding Protection (`app.py`)**:
  - Allows only `http://` and `https://` URLs on ports `80` and `443` without embedded credentials.
  - Blocks known marketplaces, `localhost`, `.local`, `.internal`, `.localdomain`, and non-public IP ranges (loopback, RFC 1918 private, link-local/cloud metadata `169.254.0.0/16`, CGNAT `100.64.0.0/10`, multicast, reserved, unspecified, and IPv4-mapped IPv6 addresses).
  - `SafeHTTPAdapter` resolves DNS once per TCP connection and connects directly to the validated socket address while keeping hostname TLS/SNI verification intact and disabling environment/HTTP proxies (`trust_env = False`).
  - Refuses cross-host redirects and HTTPS-to-HTTP downgrades.
- **CSRF & Origin Enforcement (`app.py`)**:
  - All state-changing `POST` endpoints (`/scan`, `/stop`, `/availability`, `/pinterest-pins`) require a per-session `HMAC`-verified CSRF token and validate `Sec-Fetch-Site`, `Origin`, and `Referer` headers.
- **HTTP Security Headers & Strict CSP (`app.py`)**:
  - Sets `Content-Security-Policy` with `default-src 'self'`, `script-src 'self'`, `style-src 'self'`, `object-src 'none'`, `frame-ancestors 'none'`, plus `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy`, `Cross-Origin-Resource-Policy`, and `Cache-Control: no-store` on dynamic pages.
- **CSV & XML Export Hygiene (`pins.py`, `app.py`)**:
  - Neutralizes spreadsheet formula prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`, `\n`, and leading-whitespace formulas) across every CSV export and Pinterest error report retry.
  - Uses `defusedxml.ElementTree` for untrusted sitemap XML parsing and strips invalid XML control characters with full entity escaping in `/export.xml`.
- **Container Hardening (`Dockerfile`, `compose.yaml`)**:
  - Runs under non-root `appuser` (`UID 10001`), read-only root filesystem, `cap_drop: [ALL]`, `no-new-privileges:true`, `noexec,nosuid` `/tmp` tmpfs, PID/CPU/memory limits, and Gunicorn (`1` worker with `gthread`) instead of the Flask development server.

## Reporting a Vulnerability

If you discover a security vulnerability, please do not open a public issue with exploit details. Contact the maintainer via [jasonpauledwards.com](https://jasonpauledwards.com/) with:

1. A clear description of the vulnerability and affected file/endpoint.
2. Steps or minimal proof-of-concept to reproduce.
3. Potential impact and suggested remediation, if known.
