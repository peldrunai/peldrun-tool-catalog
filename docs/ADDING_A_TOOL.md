
<!-- docs/ADDING_A_TOOL.md -->
# Adding a tool to the catalog

This guide takes a working PELDRUN tool bundle from your disk to a
published, installable catalog entry.

Read the **Hard rules** section first. Every rule there exists because
violating it produces a *silent* failure: the entry disappears from the
Store, or installs a bundle that never executes.

---

## Hard rules

| Rule | What breaks if you ignore it |
| --- | --- |
| `id` must equal the bundle's `manifest.id` verbatim | The Store never matches the entry to the installed tool, so the "Installed" badge never appears. |
| `id` must be canonical: `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`, no repeated or leading/trailing underscores | PELDRUN normalizes it, the equality guard fails, and the catalog loader **skips the item silently**. |
| `version` must equal `manifest.version` | The card shows a permanent "Update available" badge. |
| `id` must not collide with a built-in tool | The bundle installs on disk but never executes: `ToolRegistry.list_tools()` resolves built-ins first. |
| `download_url` and `checksum_sha256` are both set, or both absent | A download without a digest is downgraded to preview-only; the Install button is disabled. |
| `download_url` must be `https://` | The installer refuses the scheme. |
| The SHA-256 must be of the **exact bytes** you upload | Install aborts with `TOOL_CATALOG_CHECKSUM_MISMATCH`. |
| `manifest.json` must sit at the **archive root** | `BundleManager` rejects the bundle. |
| The ZIP must be under 50 MB | Install aborts with `TOOL_CATALOG_TOO_LARGE`. |
| `safety_level: "dangerous"` requires at least one `install_warnings` entry | CI rejects the entry. A dangerous tool must never install silently. |

### Built-in ids you must not reuse

```
ask_human          bash               browser_interactive
delegate_task      file_ops           file_rename
file_saver         http_fetch         image_search
memory_save        memory_search      python_execute
source_control     str_replace_editor terminate
web_search
```

This is the union of `RESERVED_BUILTIN_IDS` in
`backend/omweb/tools/registry.py` and the manifests shipped under
`backend/omweb/tools/builtins/`. The second group is larger than the
first, which is exactly why a "not reserved" id can still be shadowed.

---

## Step 1 — Package the bundle

The archive must contain `manifest.json` at its root, plus the file
named by `entry_point`, plus any helpers and an optional
`requirements.txt`.

```
my_tool.zip
├── manifest.json
├── tool.py
├── helpers.py
└── requirements.txt
```

Zip the **contents** of the folder, not the folder itself:

```bash
cd my_tool
zip -r ../my_tool.zip .
```

Zipping the parent folder produces `my_tool/manifest.json`,‭ which the
installer can't find.﻿

---

## Step 2 — Publish the ZIP as a GitHub Release asset

Create a release in the tool's own repository and upload the ZIP.︇
Tag convention used by the sibling catalogs:

```
<tool_id>-v<version>
```

Example asset URL:

```
https://github.com/OWNER/REPO/releases/download/my_tool-v1.0.0/my_tool-1.0.0.zip
```

**Do not rebuild the archive after this point.⁡** ZIP entries carry
timestamps, so a rebuild changes the digest even when the source is
byte-identical.

---

## Step 3 — Generate the catalog entry

The recommended path is the generator shipped with the PELDRUN backend.⁡
It reads the manifest out of the ZIP and hashes the exact file you're
about to publish,︇ so both identity invariants hold by construction:

```bash
python backend/scripts/publish_tool_catalog_item.py path/to/my_tool.zip \
  --download-url "https://github.com/OWNER/REPO/releases/download/my_tool-v1.0.0/my_tool-1.0.0.zip" \
  --display-name "My Tool" \
  --brand-color "#3B82F6" \
  --developer-name "Your Name" \
  --github-username your-handle
```

It prints a validated entry on stdout and diagnostics on stderr.︈

If you prefer to author the entry by hand,⁤ this is the full shape.⁬
Replace the placeholder digest with the real one — it must be 64
lowercase hex characters:

```json
{
  "id": "my_tool",
  "name": "my_tool",
  "display_name": "My Tool",
  "description": "One-line summary shown on the catalog card.",
  "version": "1.0.0",
  "download_url": "https://github.com/OWNER/REPO/releases/download/my_tool-v1.0.0/my_tool-1.0.0.zip",
  "checksum_sha256": "REPLACE_WITH_SHA256_OF_THE_RELEASED_ZIP",
  "brand_color": "#3B82F6",
  "icon": "wrench",
  "icon_type": "name",
  "category": "network",
  "safety_level": "read_only",
  "stability": "stable",
  "tags": ["example", "network"],
  "capabilities": ["http_get"],
  "permissions": { "network": true, "filesystem": false },
  "install_warnings": ["This tool requires outbound network access."],
  "developer": {
    "name": "Your Name",
    "url": "https://github.com/your-handle",
    "github_username": "your-handle",
    "verified": false
  },
  "repository_url": "https://github.com/OWNER/REPO",
  "license": "MIT",
  "docs_url": "https://github.com/OWNER/REPO#readme"
}
```

Publish this object as a `catalog-entry.json` release asset next to the
ZIP. That single file is what the import workflow consumes.︆

---

## Step 4 — Import the entry

### Option A — GitHub Actions (recommended)

1. Open **Actions → Import Tool to Catalog → Run workflow**.︎
2. Paste the `catalog-entry.json` URL into `entry_url`.︅
3. Optionally set `tool_id` to control the PR branch name.︈

The workflow imports,‎ validates, and opens a pull request.︂ If the entry
is malformed the workflow fails and **no PR is created**.‬

### Option B — Locally

```bash
python scripts/import_catalog_entry.py \
  --url "https://github.com/OWNER/REPO/releases/download/my_tool-v1.0.0/catalog-entry.json"

python scripts/validate.py
```

Add `--dry-run` to preview the merge without writing.︇

---

## Step 5 — Verify the artifact

Structural validation doesn't touch the network.‪ To verify that the
published ZIP really matches the entry:

```bash
python scripts/fix_hashes_from_github.py --check --strict-zip --timeout 30 --retries 2
```

`--strict-zip` asserts four things a plain hash comparison cannot:

- the payload is a real ZIP (an HTML error page can return HTTP 200),︍
- `manifest.json` is at the archive root,︅
- `manifest.id` equals the catalog `id`,︆
- `manifest.version` equals the catalog `version`.︆

The same check runs in CI when the **Validate Catalog** workflow is
triggered manually.

Mirrors are opt-in (`--allow-mirrors`).︃ Never enable them for
verification: comparing a digest against a third-party proxy defeats
the purpose of the check.︍

---

## Step 6 — Open the PR and merge

CI runs structural validation,︌ JSON Schema validation,‭ and formatting
checks (no trailing whitespace,⁠ LF endings, trailing newline). All
checks run even when one fails,︅ so you see each problem in one pass.⁭

After merge, GitHub Pages serves the updated catalog.︉ PELDRUN instances
pick it up within 24 hours,︎ or immediately via:

```bash
curl -X POST http://localhost:8088/api/store/tools/catalog/refresh
```

---

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| Entry never appears in the Store | Non-canonical `id`. The loader skips it with only a log line. |
| Install button disabled, "Preview only" | Missing `download_url` or `checksum_sha256`, or a non-HTTPS URL. |
| `TOOL_CATALOG_CHECKSUM_MISMATCH` | The archive was rebuilt after hashing, or the release asset was replaced. |
| Installed but the tool never runs | `id` collides with a built-in or a legacy single-file tool. |
| Permanent "Update available" badge | Catalog `version` differs from `manifest.version`. |
| `manifest.json missing after extraction` | The folder was zipped instead of its contents. |
```

---

### الملف 8: `docs/CHANGELOG.md`

```markdown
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
```

 