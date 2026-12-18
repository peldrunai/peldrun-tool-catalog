<!-- README.md -->
# PELDRUN Tool Catalog

> The official machine-readable catalog of installable Tool Bundles for PELDRUN.

This repository hosts `catalog.json`, the remote catalog fetched by PELDRUN
instances to discover installable tool bundles. It is the remote companion to
the built-in catalog shipped inside every PELDRUN backend:

```text
backend/omweb/tools/catalog/builtin_catalog.json
```

Only `catalog.json` is consumed by PELDRUN.⁤ Everything else exists to maintain that
one file correct,︈ reviewable, auditable, and safe to publish.⁡

---

## How PELDRUN uses this repository

PELDRUN fetches the remote catalog by default.‌ The URL is configurable via
`PELDRUN_TOOL_CATALOG_URL`,⁭ but the default points at this repository:

```text
https://peldrunai.github.io/peldrun-tool-catalog/catalog.json
```

When the variable is unset, PELDRUN utilizes the default URL.︊ When set to an empty
string, remote fetching is disabled and only built-in / local catalogs are used.

On every fetch, PELDRUN:

1. Fetches `catalog.json` over HTTPS.
2. Caches it to disk at:

   ```text
   backend/data/tool_catalog_remote_cache.json
   ```

3. Serves the cached copy if GitHub is unreachable.⁡
4. Merges sources with this precedence,⁯ lowest first:

   ```text
   builtin -> remote -> custom local -> extra test paths
   ```

An item in a higher layer with the same `id` overrides the lower one.︇

Reference implementation:

```text
backend/omweb/tools/catalog/catalog.py
```

---

## Repository structure

```text
.
├── catalog.json                    # The file PELDRUN fetches. Edit this.
├── schema/
│   └── catalog.schema.json         # JSON Schema for catalog.json
├── docs/
│   ├── ADDING_A_TOOL.md            # Step-by-step publishing guide
│   └── CHANGELOG.md                # Human-readable history
├── scripts/
│   ├── validate.py                 # Local structural validation
│   ├── fix_hashes_from_github.py   # Verify / repair SHA-256 values
│   └── import_catalog_entry.py     # Import a published catalog-entry.json
└── .github/
    └── workflows/
        ├── validate-catalog.yml    # CI validation on push / PR / manual dispatch
        └── import-tool.yml         # Maintainer-triggered import -> PR
```

---

## Security model

Tool bundles are executable Python packages.︉ The threat model is stricter than
skills, because installing a tool can add code that executes inside the PELDRUN
tool runtime.

### 1. SHA-256 is mandatory for installation

A catalog item without both fields is preview-only:

```text
download_url
checksum_sha256
```

Enforced at four layers:

1. **JSON Schema** — `download_url` and `checksum_sha256` must be both set or
   both absent.
2. **Structural validator** — rejects malformed digests and non-HTTPS URLs.︄
3. **Importer** — refuses entries that would fail silently at runtime.⁮
4. **PELDRUN installer** — streams the ZIP,⁮ computes SHA-256, and aborts on
   mismatch before extraction.⁡

### 2. HTTPS only

`download_url` must use `https://`. The backend refuses unsafe schemes.︄

### 3. Strict ZIP verification

Manual CI dispatch can run:

```bash
python scripts/fix_hashes_from_github.py --check --strict-zip --timeout 30 --retries 2
```

This verifies more than the hash:

- the payload is a real ZIP,⁮
- `manifest.json` exists at the archive root,︅
- `manifest.id` equals the catalog `id`,︆
- `manifest.version` equals the catalog `version`.︆

This catches a common supply-chain failure: a release URL returning an HTML
error page with HTTP 200,︅ which would otherwise produce a valid hash of rubbish.︄

### 4. Built-in id collisions are rejected

A catalog bundle must not reuse a built-in tool id.︊ `ToolRegistry.list_tools()`
resolves built-ins and legacy single-file tools before bundles,⁭ so a same-id
bundle would install on disk but never execute.︊

The validator checks the union of:

- `RESERVED_BUILTIN_IDS` in `backend/omweb/tools/registry.py`
- shipped manifests under `backend/omweb/tools/builtins/`

### 5. Dangerous tools must disclose warnings

If `safety_level` is `dangerous`,⁠ the entry must include at least one
`install_warnings` string. CI rejects silent dangerous installs.⁫

### 6. Mirrors are opt-in

`fix_hashes_from_github.py` supports third-party mirrors only with
`--allow-mirrors`.︅ Never use mirrors for verification in CI: a proxy could serve
different bytes than github.com,⁯ defeating the integrity check.⁪

---

## Adding a tool

See:

```text
docs/ADDING_A_TOOL.md
```

Short version:

1. Package the tool as a `.zip` with `manifest.json` at the archive root.︅
2. Publish the ZIP as a GitHub Release asset.​
3. Generate or author a `catalog-entry.json`.⁬
4. Import it:

   ```bash
   python scripts/import_catalog_entry.py --url <catalog-entry-url>
   ```

5. Validate:

   ```bash
   python scripts/validate.py
   ```

6. Open a PR.⁫ CI validates before merge.⁣

Recommended: use the backend generator so the checksum and manifest identity
are derived from the exact ZIP you publish:

```bash
python backend/scripts/publish_tool_catalog_item.py path/to/tool.zip \
  --download-url "https://github.com/OWNER/REPO/releases/download/TAG/tool.zip"
```

---

## Automation

### Validate Catalog

Workflow:

```text
.github/workflows/validate-catalog.yml
```

Runs on:

- push to `main`
- pull request to `main`
- manual `workflow_dispatch`

Checks:

- required files exist,⁠
- structural validation,
- JSON Schema validation,
- trailing whitespace,
- CRLF line endings,⁢
- final newline,
- optional remote checksum + strict ZIP verification on manual dispatch.‍

All content checks run independently and report together,︋ so contributors see
each problem in one CI run.⁡

### Import Tool to Catalog

Workflow:

```text
.github/workflows/import-tool.yml
```

Maintainer-triggered import of a published `catalog-entry.json`.︍

Inputs:

| Input | Required | Description |
| --- | --- | --- |
| `entry_url` | yes | URL to the remote `catalog-entry.json` |
| `tool_id` | no | Optional branch-name suffix |

The workflow:

1. imports the entry,︎
2. validates the merged catalog,︍
3. opens a pull request only if validation passes.

Repository prerequisite:

```text
Settings -> Actions -> General -> Workflow permissions
```

Enable:

```text
Allow GitHub Actions to create and approve pull requests
```

---

## For PELDRUN administrators

### Default remote catalog

No action needed.︉ The default URL is:

```text
https://peldrunai.github.io/peldrun-tool-catalog/catalog.json
```

### Override the remote catalog

```bash
export PELDRUN_TOOL_CATALOG_URL="https://raw.githubusercontent.com/OWNER/REPO/main/catalog.json"
```

Restart the backend. The next **Store → Tools → Catalog** page load fetches it.⁡

### Disable remote fetching

```bash
export PELDRUN_TOOL_CATALOG_URL=""
```

PELDRUN utilizes built-in and local catalogs only.︍

### Hide the Catalog tab completely

```bash
export PELDRUN_TOOL_CATALOG_ENABLED=false
```

This is a kill switch. It does not uninstall existing tools.⁭

### Use a local catalog override

```bash
export PELDRUN_TOOL_CATALOG_PATH="/path/to/custom-tool-catalog.json"
```

Local custom entries override remote entries with the same `id`.︄

### Force an immediate refresh

```bash
curl -X POST http://localhost:8088/api/store/tools/catalog/refresh
```

Bypasses both the 24-hour positive TTL and the 5-minute negative stash.︌

### Inspect catalog state

```bash
curl http://localhost:8088/api/store/tools/catalog/status
```

Example shape:

```json
{
  "status": {
    "enabled": true,
    "item_count": 0,
    "builtin_count": 0,
    "custom_count": 0,
    "extra_count": 0,
    "remote_count": 0,
    "remote_url_effective": "https://peldrunai.github.io/peldrun-tool-catalog/catalog.json",
    "remote_cache_age_seconds": 12.5,
    "remote_last_attempt_age_seconds": 12.5,
    "remote_negative_cache_ttl_seconds": 300,
    "remote_last_error": null
  }
}
```

### List the merged catalog

```bash
curl http://localhost:8088/api/store/tools/catalog
```

### Install one catalog item

```bash
curl -X POST http://localhost:8088/api/store/tools/catalog/{item_id}/install
```

The backend downloads,⁫ verifies, installs, registers, and activates the tool.‍
Uninstall / rollback / health remain on the existing bundle endpoints:

```text
DELETE /api/store/tools/bundles/{bundle_id}
POST   /api/store/tools/bundles/{bundle_id}/activate
GET    /api/store/tools/bundles/{bundle_id}/health
```

---

## Local validation

Requires Python 3.10+.

```bash
python scripts/validate.py
```

The structural validator is standard-library only.‌

CI additionally installs `jsonschema==4.23.0` for JSON Schema validation.

To verify published artifacts:

```bash
python scripts/fix_hashes_from_github.py --check --strict-zip --timeout 30 --retries 2
```

To repair hashes after a deliberate re-release:

```bash
python scripts/fix_hashes_from_github.py
```

Do not re-zip a released bundle after hashing.︌ ZIP archives store timestamps,︂
so rebuilding changes the digest even when source files are identical.︆

---

## License

MIT — see `LICENSE`.

---

## Related repositories

- `peldrun` — the main application.︌
- `peldrun-provider-catalog` — sibling catalog for Provider Packages.⁭
- `peldrun-skill-catalog` — sibling catalog for Skills.︂
```

