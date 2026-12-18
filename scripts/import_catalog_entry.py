#!/usr/bin/env python3
# scripts/import_catalog_entry.py
"""
Fetch a remote catalog-entry.json and merge it into the local catalog.

Add a new tool by pointing this script at the entry published alongside
its GitHub Release:

    python scripts/import_catalog_entry.py \
        --url https://github.com/OWNER/REPO/releases/download/v1.0.0/catalog-entry.json

The script:
  1. Downloads the entry over http(s) with bounded time / size / redirects.
  2. Validates the fields whose failure would be SILENT at runtime.
  3. Loads the local catalog.json.
  4. Replaces any existing item with the same id (idempotent), or appends.
  5. Bumps updated_at to the current UTC timestamp.
  6. Writes catalog.json atomically with LF endings and a trailing newline.

Why entry-level validation lives here
-------------------------------------
scripts/validate.py is the exhaustive gate, but it runs AFTER the write.
The checks below are the ones that fail silently in production rather
than loudly in CI, so they must block the merge itself:

  * a non-canonical id is SKIPPED by the backend catalog loader with only
    a log line -- the entry simply never appears in the Store;
  * a built-in id collision installs a bundle that can never execute,
    because ToolRegistry resolves built-ins before bundles;
  * a download_url without checksum_sha256 downgrades the item to
    preview-only, so the Install button is silently disabled.

Design constraints
------------------
* Stdlib only -- no requests, no httpx.
* Bounded network -- hard timeout, size cap, redirect limit.
* Atomic write -- a crash mid-write leaves the previous catalog intact.
* Idempotent -- re-running with the same URL yields the same file
  (modulo updated_at).

Exit codes
----------
    0 -- success (or --dry-run completed)
    1 -- invalid arguments
    2 -- fetch failed (network / HTTP / size / timeout)
    3 -- entry is not valid JSON, or fails the fatal-field checks
    4 -- catalog.json missing / invalid, or write failed
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_CATALOG_PATH = Path("catalog.json")
FETCH_TIMEOUT_SECONDS = 30.0
MAX_ENTRY_BYTES = 2 * 1024 * 1024
MAX_REDIRECTS = 3

USER_AGENT = (
    "peldrun-tool-catalog-importer/1.0 "
    "(+https://github.com/peldrunai/peldrun-tool-catalog)"
)

TOOL_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# Union of RESERVED_BUILTIN_IDS (registry.py) and the manifests shipped
# under backend/omweb/tools/builtins/. Keep in sync with validate.py.
BUILTIN_IDS = {
    "ask_human", "bash", "browser_interactive", "delegate_task", "file_ops",
    "file_rename", "file_saver", "http_fetch", "image_search", "memory_save",
    "memory_search", "python_execute", "source_control", "str_replace_editor",
    "terminate", "web_search",
}


def sanitize_like_registry(raw_name: str) -> str:
    """Literal copy of registry.py::sanitize_tool_identifier."""
    clean = re.sub(r"[^a-zA-Z0-9_-]", "_", raw_name.strip())
    clean = re.sub(r"_+", "_", clean).strip("_")
    if not clean:
        clean = "custom_tool"
    return clean[:64]


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

def _fetch_json(url: str) -> Dict[str, Any]:
    """Download `url` and parse it as JSON, with hard bounds."""
    if not url.lower().startswith(("http://", "https://")):
        raise RuntimeError(f"URL scheme must be http or https, got {url!r}")

    class _LimitedRedirect(urllib.request.HTTPRedirectHandler):
        max_repeats = MAX_REDIRECTS
        max_redirections = MAX_REDIRECTS

    opener = urllib.request.build_opener(_LimitedRedirect())
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )

    try:
        with opener.open(request, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            if status != 200:
                raise RuntimeError(f"HTTP {status} from {url}")

            chunks: List[bytes] = []
            total = 0
            while True:
                chunk = resp.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ENTRY_BYTES:
                    raise RuntimeError(
                        f"Entry exceeds {MAX_ENTRY_BYTES} bytes "
                        f"(aborted at {total})."
                    )
                chunks.append(chunk)
            raw = b"".join(chunks)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} from {url}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Could not fetch {url}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise RuntimeError(
            f"Fetch timed out after {FETCH_TIMEOUT_SECONDS:.0f}s: {url}"
        ) from exc
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Fetch failed for {url}: {exc}") from exc

    try:
        parsed = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise RuntimeError(f"Entry is not valid UTF-8: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Entry is not valid JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise RuntimeError(
            f"Entry must be a JSON object, got {type(parsed).__name__}"
        )
    return parsed


# ---------------------------------------------------------------------------
# Fatal-field validation
# ---------------------------------------------------------------------------

def _validate_entry(entry: Dict[str, Any]) -> None:
    """Reject entries whose defects would be silent at runtime."""
    entry_id = entry.get("id")
    if not isinstance(entry_id, str) or not entry_id.strip():
        raise RuntimeError("Entry is missing a non-empty string 'id' field.")

    if not TOOL_ID_PATTERN.match(entry_id):
        raise RuntimeError(
            f"id {entry_id!r} must match {TOOL_ID_PATTERN.pattern}."
        )
    if sanitize_like_registry(entry_id) != entry_id:
        raise RuntimeError(
            f"id {entry_id!r} is not canonical: PELDRUN normalizes it to "
            f"{sanitize_like_registry(entry_id)!r} and would SKIP the entry "
            f"silently. Use the normalized id in the bundle manifest too."
        )

    for field in ("name", "version", "description"):
        value = entry.get(field)
        if not isinstance(value, str) or not value.strip():
            raise RuntimeError(
                f"Entry is missing a non-empty string {field!r} field."
            )

    url = entry.get("download_url")
    checksum = entry.get("checksum_sha256")
    has_url = isinstance(url, str) and bool(url)
    has_hash = isinstance(checksum, str) and bool(checksum)

    if has_url and not url.lower().startswith("https://"):
        raise RuntimeError(f"download_url must use https://, got {url!r}")
    if has_hash and not SHA256_HEX_PATTERN.match(checksum):
        raise RuntimeError(
            "checksum_sha256 must be a 64-character lowercase hex digest."
        )
    if has_url != has_hash:
        raise RuntimeError(
            "download_url and checksum_sha256 must be both set or both "
            "absent. A download without a published SHA-256 is silently "
            "downgraded to preview-only by PELDRUN."
        )

    if has_url and entry_id in BUILTIN_IDS:
        raise RuntimeError(
            f"id {entry_id!r} collides with a built-in tool. "
            f"ToolRegistry resolves built-ins before bundles, so this "
            f"bundle would install but never execute. Choose another id."
        )


# ---------------------------------------------------------------------------
# Catalog load / write / merge
# ---------------------------------------------------------------------------

def _load_catalog(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        raise RuntimeError(f"Catalog not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Catalog at {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Catalog at {path} must be a JSON object.")
    if not isinstance(data.get("items"), list):
        raise RuntimeError(f"Catalog at {path} has no 'items' array.")
    return data


def _write_catalog(path: Path, data: Dict[str, Any]) -> None:
    serialized = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(serialized, encoding="utf-8", newline="\n")
        tmp.replace(path)
    except OSError as exc:
        raise RuntimeError(f"Could not write {path}: {exc}") from exc
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _merge(
    catalog: Dict[str, Any],
    entry: Dict[str, Any],
    *,
    touch_timestamp: bool,
) -> str:
    """Replace by id, or append. Returns 'replaced' or 'added'."""
    entry_id = entry["id"]
    items = catalog["items"]

    for idx, existing in enumerate(items):
        if isinstance(existing, dict) and existing.get("id") == entry_id:
            items[idx] = entry
            action = "replaced"
            break
    else:
        items.append(entry)
        action = "added"

    if touch_timestamp:
        catalog["updated_at"] = datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )
    return action


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch a remote catalog-entry.json and merge it into the "
            "local catalog.json."
        ),
    )
    parser.add_argument(
        "--url", required=True,
        help="Direct http(s) URL to a catalog-entry.json file.",
    )
    parser.add_argument(
        "--catalog", type=Path, default=DEFAULT_CATALOG_PATH,
        help=f"Catalog file to update (default: {DEFAULT_CATALOG_PATH}).",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Fetch and merge in memory, print a summary, do not write.",
    )
    parser.add_argument(
        "--no-touch-timestamp", action="store_true",
        help="Do not update 'updated_at'. Rarely what you want.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str]) -> int:
    args = _parse_args(argv)

    url = args.url.strip()
    if not url:
        print("error: --url must not be empty", file=sys.stderr)
        return 1

    catalog_path = Path(args.catalog).resolve()

    print(f"Fetching: {url}")
    try:
        entry = _fetch_json(url)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        _validate_entry(entry)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3

    try:
        catalog = _load_catalog(catalog_path)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4

    action = _merge(
        catalog, entry, touch_timestamp=not args.no_touch_timestamp
    )

    print()
    print(f"Entry id:        {entry['id']}")
    print(f"Entry version:   {entry.get('version', '?')}")
    checksum = entry.get("checksum_sha256")
    if checksum:
        print(f"SHA-256:         {checksum[:16]}...")
    if entry.get("download_url"):
        print(f"Download URL:    {entry['download_url']}")
    print()
    print(f"Action:          {action}")
    print(f"Catalog:         {catalog_path}")
    print(f"Total items:     {len(catalog['items'])}")

    if args.dry_run:
        print()
        print("Dry run - no files were written.")
        return 0

    try:
        _write_catalog(catalog_path, catalog)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 4

    print()
    print("Wrote catalog.json")
    print("Next: python scripts/validate.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))