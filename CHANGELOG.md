# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

### Added

- Optional API key authentication for the REST API: set `SHERLOCK_API_KEY` and
  send the key in the `X-API-Key` header. `/health` and the API docs stay open;
  the dashboard gained an "API Access" settings card that stores the key in the
  browser and sends it automatically.
- Optional per-IP rate limiting with an in-memory token bucket
  (`RATE_LIMIT_ENABLED`, `RATE_LIMIT_MAX_REQUESTS`, `RATE_LIMIT_WINDOW_SECONDS`);
  requests over the limit receive `429` with a `Retry-After` header.

### Changed

- Expanded the README roadmap with candidate features for lead intelligence,
  campaign efficiency and data visualization.

See the [roadmap](README.md#roadmap) for planned work.

## [1.1.1] - 2026-12-28

### Changed

- Refreshed the project roadmap: future-oriented items grouped into
  "Next up" and "Exploring" instead of listing already shipped features.
- README feature list now mentions the responsive mobile layout and the
  deployment healthcheck script.
- CONTRIBUTING: removed integration ideas that are not part of the roadmap.

### Dependencies

- Playwright 1.58.0 → 1.66.1, Docker base image updated to v1.66.1-jammy.
- lucide-react 1.16.0 → 1.96.0.
- postcss 8.5.14 → 8.5.35.
- Development requirements: pytest ≥ 9.2.0, ruff ≥ 0.17.8.

## [1.1.0] - 2026-12-28

### Added

- Mobile optimization for the dashboard: bottom tab bar with safe-area
  support, card-style recipient lists on small screens, full-width actions
  and a dialog overflow fix.
- Deployment healthcheck script (`scripts/healthcheck.py`) that verifies the
  crawler API and the dashboard of a running instance.
- Dependabot configuration for weekly updates of Python, npm and GitHub
  Actions dependencies.

### Changed

- Aligned the version number across `core`, the dashboard package and this
  changelog (`core` previously reported 2.0.0 while the release was 1.0.0).
- CI installs the full development requirements and runs the unit tests with
  the repository root on the Python path (`pytest.ini`).

### Fixed

- Restored the CI workflow that had been removed; the Python job failed
  before because `core` was not importable from the test run.

## [1.0.0] - 2026-11-14

### Added

- Google Maps company extraction with ratings, reviews, opening hours and
  attributes.
- Email enrichment from company websites.
- FastAPI REST API with a persistent job queue.
- Next.js dashboard for crawls, results, exports, SMTP campaigns and settings.
- Email blacklist with CSV/XLSX import.
- Docker Compose deployment for crawler and UI.
- Bundled cookie-consent extension for reproducible browser behavior.
- Optional persistent Chrome profile via `CHROME_PROFILE_PATH` and
  `use_persistent_profile`.
- Repository documentation, screenshots, demo fixtures and screenshot tooling.
- GitHub issue/PR templates and third-party notices.

### Changed

- Standardized documentation around Docker ports `6970` (API) and `3008` (UI).
- Improved the results table truncation for long websites and emails.
- Improved the dashboard header, page hierarchy and error-state colors.
- Updated the README with a visual overview, quick start and use cases.

### Security

- Removed the local Chrome profile from Git history. Browser profiles can
  contain cookies, login data and session storage and must never be committed.
- Added `SECURITY.md` and a browser-profile security guide.

### Fixed

- Corrected clone and port instructions.
- Added the missing contributing guide referenced by the README.
- Prevented long URLs/emails from overlapping adjacent table columns.
