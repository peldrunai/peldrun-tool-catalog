#!/usr/bin/env python3
# scripts/fix_hashes_from_github.py
"""
Verify and fix checksum_sha256 values in catalog.json.

For every item with a download_url, download the artifact, compute its
SHA-256, and either report the difference (--check) or write the correct
hash back (default fix mode). The file is also rewritten when it does not
end with a trailing LF, so a plain run keeps the catalog in a state the
CI accepts.

Two deliberate hardenings over a naive hash-sync script
------------------------------------------------------
1. Mirrors are OPT-IN (--allow-mirrors). Verifying a checksum against a
   third-party proxy defeats the purpose of verification: the proxy could
   serve different bytes than github.com. Enable only on networks where
   github.com is unreachable, and only in fix mode, never in CI.

2. --strict-zip validates the PAYLOAD, not just its digest. A release URL
   that returns an HTML error page with HTTP 200 would otherwise produce
   a perfectly valid hash of garbage. Strict mode requires:
     - a real ZIP signature,
     - manifest.json at the archive root,
     - manifest.id      == catalog item id,
     - manifest.version == catalog item version.
   The last two matter because BundleManager registers manifest.id and
   manifest.version verbatim: any drift produces a Store card that never
   shows "Installed", or a permanent "Update available" badge.

Proxy support: urllib honours HTTPS_PROXY / HTTP_PROXY automatically.

Exit codes
----------
    0   All checksums match, or all fixes were applied successfully.
    1   At least one download failed, one checksum mismatched (--check),
        or one strict-zip assertion failed.
    2   Configuration problem (catalog missing or invalid JSON).

Usage
-----
    python scripts/fix_hashes_from_github.py
    python scripts/fix_hashes_from_github.py --check --strict-zip --timeout 30 --retries 2
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = REPO_ROOT / "catalog.json"

USER_AGENT = (
    "PELDRUN-Tool-Catalog-Sync/1.0 "
    "(+https://github.com/peldrunai/peldrun-tool-catalog)"
)

DEFAULT_TIMEOUT = 30.0
DEFAULT_RETRIES = 2
CHUNK_SIZE = 64 * 1024

# Must match MAX_TOOL_ZIP_BYTES in backend/omweb/tools/catalog/catalog.py.
# Catching an oversized bundle here saves the user a failed install.
MAX_ZIP_BYTES = 50 * 1024 * 1024

# Local-file-header, end-of-central-directory, spanning signature.
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")

MANIFEST_FILENAME = "manifest.json"

# Fallback prefixes, used ONLY with --allow-mirrors. Order matters.
MIRRORS = (
    "https://ghproxy.net",
    "https://gh-proxy.com",
    "https://ghfast.top",
)


def _download_once(
    url: str,
    *,
    timeout: float,
    keep_bytes: bool,
) -> Tuple[str, Optional[bytes], int]:
    """
    Stream `url`, returning (sha256_hex, payload_or_None, byte_count).

    The payload is retained only when the caller needs to inspect it
    (strict-zip mode); otherwise hashing is fully streaming.
    """
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    sha = hashlib.sha256()
    buffer = bytearray() if keep_bytes else None
    total = 0

    with urllib.request.urlopen(request, timeout=timeout) as response:
        while True:
            chunk = response.read(CHUNK_SIZE)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_ZIP_BYTES:
                raise RuntimeError(
                    f"artifact exceeds {MAX_ZIP_BYTES} bytes "
                    f"(aborted at {total}); PELDRUN would refuse this install"
                )
            sha.update(chunk)
            if buffer is not None:
                buffer.extend(chunk)

    if total == 0:
        raise RuntimeError("artifact is empty (0 bytes)")

    return sha.hexdigest(), (bytes(buffer) if buffer is not None else None), total


def _download(
    url: str,
    *,
    timeout: float,
    retries: int,
    keep_bytes: bool,
    allow_mirrors: bool,
) -> Tuple[str, Optional[bytes], int]:
    """
    Download with bounded retries, then optional mirror fallback.

    Retries cover transient network faults only. A permanent HTTP error
    (404, 403) is not retried: it will not fix itself, and retrying just
    slows the CI run down.
    """
    last_error: Optional[Exception] = None

    for attempt in range(retries + 1):
        try:
            return _download_once(url, timeout=timeout, keep_bytes=keep_bytes)
        except urllib.error.HTTPError as exc:
            last_error = exc
            if 400 <= exc.code < 500 and exc.code != 429:
                break
            print(f"  [RETRY {attempt + 1}/{retries}] HTTP {exc.code}")
        except Exception as exc:
            last_error = exc
            print(f"  [RETRY {attempt + 1}/{retries}] {exc}")
        if attempt < retries:
            time.sleep(min(2 ** attempt, 5))

    print(f"  [DIRECT-FAIL] {last_error}")

    if allow_mirrors:
        for prefix in MIRRORS:
            print(f"  [MIRROR] {prefix}")
            try:
                return _download_once(
                    f"{prefix}/{url}", timeout=timeout, keep_bytes=keep_bytes
                )
            except Exception as exc:
                last_error = exc
                print(f"  [MIRROR-FAIL] {exc}")

    raise RuntimeError(str(last_error))


def _strict_zip_errors(payload: bytes, item: Dict[str, Any]) -> List[str]:
    """Assert the payload really is the tool bundle this item claims."""
    errors: List[str] = []
    item_id = item.get("id", "unknown")

    if not payload.startswith(ZIP_MAGICS):
        errors.append(
            f"{item_id}: payload is not a ZIP (first bytes "
            f"{payload[:8]!r}). A release URL serving an HTML error page "
            f"with HTTP 200 lands here."
        )
        return errors

    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except Exception as exc:
        errors.append(f"{item_id}: payload is not a readable ZIP: {exc}")
        return errors

    with archive:
        names = archive.namelist()
        if MANIFEST_FILENAME not in names:
            errors.append(
                f"{item_id}: {MANIFEST_FILENAME} is not at the archive root. "
                f"BundleManager requires it there; re-zip the CONTENTS of "
                f"the bundle folder, not the folder itself."
            )
            return errors

        try:
            manifest = json.loads(
                archive.read(MANIFEST_FILENAME).decode("utf-8")
            )
        except Exception as exc:
            errors.append(f"{item_id}: manifest.json unreadable: {exc}")
            return errors

    if not isinstance(manifest, dict):
        errors.append(f"{item_id}: manifest.json root is not an object")
        return errors

    manifest_id = manifest.get("id")
    if manifest_id != item_id:
        errors.append(
            f"{item_id}: manifest.id is {manifest_id!r}. BundleManager "
            f"registers manifest.id verbatim, so the Store would never "
            f"match this catalog entry to the installed tool."
        )

    manifest_version = manifest.get("version")
    if manifest_version != item.get("version"):
        errors.append(
            f"{item_id}: manifest.version is {manifest_version!r} but the "
            f"catalog advertises {item.get('version')!r}. The card would "
            f"show a permanent 'Update available' badge."
        )

    return errors


def _write_catalog(path: Path, catalog: Dict[str, Any]) -> None:
    """
    Persist with LF endings and a trailing newline.

    newline="\\n" forces LF on Windows too; the CI rejects CRLF and a
    missing final newline, so normalizing here keeps local runs clean.
    """
    path.write_text(
        json.dumps(catalog, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify or fix checksum_sha256 values in catalog.json.",
    )
    parser.add_argument(
        "--catalog", type=Path, default=DEFAULT_CATALOG_PATH,
        help=f"Catalog file to process (default: {DEFAULT_CATALOG_PATH}).",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="Verify only; never write. Exit 1 on any mismatch.",
    )
    parser.add_argument(
        "--strict-zip", action="store_true",
        help="Assert ZIP signature, root manifest.json, and id/version match.",
    )
    parser.add_argument(
        "--timeout", type=float, default=DEFAULT_TIMEOUT,
        help=f"Per-request timeout in seconds (default: {DEFAULT_TIMEOUT}).",
    )
    parser.add_argument(
        "--retries", type=int, default=DEFAULT_RETRIES,
        help=f"Retries for transient failures (default: {DEFAULT_RETRIES}).",
    )
    parser.add_argument(
        "--allow-mirrors", action="store_true",
        help="Fall back to third-party mirrors. Never use this in CI.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    args = _parse_args(argv)
    path: Path = args.catalog

    if not path.is_file():
        print(f"Error: {path} not found", file=sys.stderr)
        return 2

    try:
        original_text = path.read_text(encoding="utf-8")
        catalog = json.loads(original_text)
    except json.JSONDecodeError as exc:
        print(f"Error: invalid JSON in {path}: {exc}", file=sys.stderr)
        return 2

    items = catalog.get("items", [])
    if not items:
        print("No items in catalog.")
        # An empty catalog still has to satisfy the CI formatting contract.
        # Returning here without normalizing used to leave a missing final
        # newline in place, so the repair path advertised in README did
        # nothing for a zero-item catalog. --check must never write, so
        # normalization stays fix-mode only.
        if not args.check and not original_text.endswith("\n"):
            _write_catalog(path, catalog)
            print(f"Normalized {path} (added trailing newline)")
        return 0

    mode = "CHECK" if args.check else "FIX"
    print(f"Catalog: {path}")
    print(f"Mode:    {mode}  strict_zip={args.strict_zip}")
    print(f"Items:   {len(items)}\n")

    updated = 0
    failed = 0

    for item in items:
        item_id = item.get("id", "unknown")
        url = item.get("download_url")

        if not url:
            print(f"[SKIP] {item_id}: no download_url (preview-only)")
            continue

        print(f"[FETCH] {item_id} -> {url}")
        try:
            actual, payload, size = _download(
                url,
                timeout=args.timeout,
                retries=args.retries,
                keep_bytes=args.strict_zip,
                allow_mirrors=args.allow_mirrors,
            )
        except Exception as exc:
            print(f"  [ERROR] {exc}")
            failed += 1
            continue

        print(f"  [SIZE] {size} bytes")

        if args.strict_zip and payload is not None:
            problems = _strict_zip_errors(payload, item)
            if problems:
                for problem in problems:
                    print(f"  [STRICT-FAIL] {problem}")
                failed += 1
                continue
            print("  [STRICT-OK] ZIP signature, root manifest, id/version")

        current = item.get("checksum_sha256")
        if current == actual:
            print(f"  [OK] {actual}")
            continue

        if args.check:
            print("  [MISMATCH]")
            print(f"    catalog: {current}")
            print(f"    actual:  {actual}")
            failed += 1
            continue

        item["checksum_sha256"] = actual
        updated += 1
        print("  [FIXED]")
        print(f"    old: {current}")
        print(f"    new: {actual}")

    print()

    if args.check:
        if failed:
            print(f"{failed} item(s) failed verification.")
            return 1
        print("All checksums verified.")
        return 0

    needs_rewrite = updated > 0 or not original_text.endswith("\n")
    if needs_rewrite:
        _write_catalog(path, catalog)
        if updated:
            print(f"Updated {updated} checksum(s) in {path}")
        else:
            print(f"Normalized {path} (added trailing newline)")
    else:
        print("No changes needed.")

    if failed:
        print(f"\n{failed} package(s) failed to download")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())