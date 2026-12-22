#!/usr/bin/env python3
# scripts/normalize_formatting.py
"""
Repair the formatting rules that CI enforces on the catalog JSON files.

The Validate Catalog workflow fails on three byte-level conditions:

    1. trailing whitespace on any line
    2. CRLF (or bare CR) line endings
    3. a missing final newline

This script fixes all three, in place, for exactly the files CI inspects.
It exists because scripts/fix_hashes_from_github.py only ever touches
catalog.json -- it never sees schema/catalog.schema.json, so a formatting
defect in the schema had no repair path at all.

Design constraints
------------------
* BYTE-LEVEL normalization only. The JSON is never re-serialized, so the
  schema keeps its authored key order and indentation and the diff stays
  limited to the bytes that actually violated a rule.
* Idempotent. Running it twice produces no second change.
* --check never writes. It reports what would change and exits non-zero,
  so it can be used as a pre-push gate.
* A leading UTF-8 BOM is stripped. PowerShell 5's
  `Set-Content -Encoding UTF8` emits one, and json.loads rejects it, which
  would fail the CI schema step with an opaque parse error.

Exit codes
----------
    0   Every file already clean, or every repair applied successfully.
    1   --check found at least one file that needs repair.
    2   I/O failure, or a file is not valid UTF-8 JSON.

Usage
-----
    python scripts/normalize_formatting.py
    python scripts/normalize_formatting.py --check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent

# Must stay in lockstep with the file list in the CI formatting steps.
TARGETS: Tuple[str, ...] = (
    "catalog.json",
    "schema/catalog.schema.json",
)

_TRAILING_WS = re.compile(r"[ \t]+$")
_BOM = "\ufeff"


def normalize(data: bytes) -> bytes:
    """
    Return `data` with LF endings, no trailing whitespace, one final LF.

    Empty files are returned untouched: the CI newline check skips them
    via `[ -s "$f" ]`, so inventing a newline would create a diff for a
    file CI does not even inspect.
    """
    if not data:
        return data

    text = data.decode("utf-8")
    if text.startswith(_BOM):
        text = text[len(_BOM):]

    # Normalize CRLF and bare CR before splitting so a lone CR cannot
    # survive as an invisible line separator.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(_TRAILING_WS.sub("", line) for line in text.split("\n"))
    text = text.rstrip("\n") + "\n"
    return text.encode("utf-8")


def describe(before: bytes, after: bytes) -> List[str]:
    """Human-readable list of the rules this file violated."""
    reasons: List[str] = []
    if before.startswith(_BOM.encode("utf-8")):
        reasons.append("stripped UTF-8 BOM")
    if b"\r" in before:
        reasons.append("converted CRLF/CR to LF")
    if any(_TRAILING_WS.search(line) for line in before.decode("utf-8").split("\n")):
        reasons.append("removed trailing whitespace")
    if before and not before.endswith(b"\n"):
        reasons.append("added final newline")
    elif before.endswith(b"\n\n"):
        reasons.append("collapsed trailing blank lines")
    if not reasons and before != after:
        reasons.append("normalized")
    return reasons


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Normalize line endings, trailing whitespace, and the final "
            "newline in the catalog JSON files CI inspects."
        ),
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Report what would change; never write. Exit 1 if anything would.",
    )
    args = parser.parse_args(argv)

    dirty = 0
    errors = 0

    for rel in TARGETS:
        path = REPO_ROOT / rel
        if not path.is_file():
            print(f"[MISSING] {rel}")
            errors += 1
            continue

        try:
            before = path.read_bytes()
        except OSError as exc:
            print(f"[ERROR] {rel}: {exc}")
            errors += 1
            continue

        try:
            after = normalize(before)
        except UnicodeDecodeError as exc:
            print(f"[ERROR] {rel}: not valid UTF-8: {exc}")
            errors += 1
            continue

        # Guard against silently "repairing" a broken document into a
        # differently broken one. Structural validity is validate.py's job;
        # here we only refuse to write something that is not JSON at all.
        if after:
            try:
                json.loads(after.decode("utf-8"))
            except json.JSONDecodeError as exc:
                print(f"[ERROR] {rel}: not valid JSON: {exc}")
                errors += 1
                continue

        if before == after:
            print(f"[OK]    {rel} ({len(before)} bytes)")
            continue

        dirty += 1
        reasons = ", ".join(describe(before, after))
        if args.check:
            print(f"[DIRTY] {rel}: {reasons}")
            continue

        try:
            path.write_bytes(after)
        except OSError as exc:
            print(f"[ERROR] {rel}: could not write: {exc}")
            errors += 1
            continue
        print(f"[FIXED] {rel}: {reasons} ({len(before)} -> {len(after)} bytes)")

    print()
    if errors:
        print(f"{errors} file(s) could not be processed.")
        return 2
    if args.check and dirty:
        print(f"{dirty} file(s) need normalization. Run without --check.")
        return 1
    if dirty:
        print(f"Normalized {dirty} file(s).")
    else:
        print("All files already conform to the CI formatting rules.")
    return 0


if __name__ == "__main__":
    sys.exit(main())