
<!-- docs/CHANGELOG.md -->
# Changelog

All notable changes to the PELDRUN Tool Catalog are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
This repository publishes a single consumed artifact, `catalog.json`;
version numbers below describe the catalog repository itself, not the
version of any individual tool. Tool versions live in each entry's
`version` field and must match that bundle's `manifest.version`.

## [Unreleased]

### Pending

- First tool entries. `catalog.json` currently ships an empty `items`
  array, so PELDRUN renders the Catalog tab with a "Catalog is empty"
  state. This is expected, not a defect.

## [1.0.0] - 2026-12-15

### Added

- `catalog.json` — the single file PELDRUN fetches over HTTPS via
  `PELDRUN_TOOL_CATALOG_URL`.
- `schema/catalog.schema.json` — Draft-07 JSON Schema mirroring
  `omweb.tools.catalog.schema.ToolCatalogItem`, excluding the
  backend-computed `installable` / `installability_reason` fields.
  Strict `additionalProperties: false` so authoring typos fail CI
  instead of being silently tolerated by the runtime model.
- `scripts/validate.py` — dependency-free structural validator.
  Collects every error in one pass. Includes two tool-specific guards:
  - canonical-id equality against a literal copy of
    `sanitize_tool_identifier`, because a regex match alone lets
    `my__tool` through while the backend silently skips it;
  - built-in id collision detection across the union of
    `RESERVED_BUILTIN_IDS` and the shipped `builtins/` manifests.
- `scripts/fix_hashes_from_github.py` — checksum verification and
  repair with `--check`, `--strict-zip`, `--timeout`, `--retries`, and
  opt-in `--allow-mirrors`. Strict mode validates the payload identity
  (ZIP signature, root manifest, matching id and version), not just its
  digest.
- `scripts/import_catalog_entry.py` — bounded, atomic, idempotent merge
  of a remote `catalog-entry.json`, rejecting the defects that would
  fail silently at runtime before writing anything.
- `.github/workflows/validate-catalog.yml` — CI running structural,
  JSON Schema, and formatting checks independently and aggregating the
  outcome, plus opt-in remote checksum verification on manual dispatch.
- `.github/workflows/import-tool.yml` — maintainer-triggered import that
  validates the merged catalog before opening a pull request.
- `docs/ADDING_A_TOOL.md` — end-to-end publishing guide with the hard
  rules and a troubleshooting table.

### Security

- Installability requires both an HTTPS `download_url` and a 64-character
  lowercase `checksum_sha256`. Enforced in the schema, the structural
  validator, the importer, and at install time by the backend.
- `safety_level: "dangerous"` requires at least one `install_warnings`
  entry, so a dangerous tool can never be published without disclosing
  why.
- Third-party download mirrors are disabled by default and must never be
  used for verification: a proxy could serve different bytes than
  github.com, which would defeat the integrity check.