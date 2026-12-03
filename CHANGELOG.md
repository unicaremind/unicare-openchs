# Changelog

All notable changes to `unicare-openchs` are documented in this file.

## [0.1.0] - 2026-12-03

### Added
- Public GitHub Actions CI workflow (`.github/workflows/ci.yml`) with automated
  open-source hygiene checks blocking tracked `.xlsx` workbooks and host-specific
  absolute paths.
- Open-source governance documentation (`NOTICE`, `SECURITY.md`, `CONTRIBUTING.md`).

### Changed
- Sanitized host-specific local filesystem paths across tests and specification
  documents.
- Guarded workbook-dependent tests so the full public test suite passes cleanly
  without distributing third-party `.xlsx` files.
