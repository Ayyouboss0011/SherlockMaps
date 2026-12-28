# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

### Added

- Email verification before sending: a new `POST /emails/verify` endpoint
  checks addresses in stages (syntax, DNS MX/A records, SMTP `RCPT TO`
  handshake, catch-all detection) without sending any email. Campaigns can
  opt in via `"verify": true` on `POST /emails/send`; addresses proven
  undeliverable are skipped and recorded in the send history. The dashboard
  gained a "Verify addresses" action, per-recipient verdict badges and a
  "Verify before sending" toggle.

### Changed

- Expanded the README roadmap with candidate features for lead intelligence,
  campaign efficiency and data visualization.

### Dependencies

- Added `dnspython` (DNS MX/A lookups for email verification).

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
