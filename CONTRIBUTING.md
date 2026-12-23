# Contributing to CatalogRipper

Thank you for your interest in improving CatalogRipper. Please review `LICENSE` before redistributing or deploying proprietary components.

## Local Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Run the development server locally:

```bash
python -m flask --app app run --host 127.0.0.1 --port 8000
```

## Verification Checks

Run all quality, security, dependency, and unit/integration checks before opening a pull request:

```bash
ruff check .
bandit -r . -x ./tests
pip-audit -r requirements.txt
python -m unittest discover -s tests -v
docker compose config -q
```

## Coding Guidelines

- Keep functions focused, avoid duplicated logic, and use parameterized SQL queries only (no string-concatenated SQL).
- Do not add `#nosec` suppressions; fix underlying patterns cleanly.
- Do not make live network requests in tests—mock `socket.getaddrinfo` and `requests.Session.get` cleanly.
- Ensure any new HTML forms include `{{ csrf_token() }}`, avoid inline `<style>`/`<script>` attributes (CSP forbids `'unsafe-inline'`), and preserve keyboard accessibility.
- Include unit or security regression tests for every bug fix or feature change.

## Pull Request Process

1. Create a descriptive feature or hardening branch from `main`.
2. Update documentation (`README.md`, `CHANGELOG.md`, `docs/ARCHITECTURE.md`) when behavior, routes, or configuration change.
3. Ensure GitHub Actions CI (`ci.yml`) passes cleanly.
