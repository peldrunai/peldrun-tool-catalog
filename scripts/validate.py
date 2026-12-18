#!/usr/bin/env python3
# scripts/validate.py
"""
Local validation for catalog.json (PELDRUN Tool Catalog).

Mirrors the checks performed by the CI workflow
(.github/workflows/validate-catalog.yml) so contributors can catch
problems BEFORE pushing. No third-party dependencies -- only the
Python standard library -- so it runs on any machine with Python 3.10+.

Checks
------
    1. catalog.json exists and parses as JSON.
    2. schema_version is a supported integer (currently only 1).
    3. Every item in "items" is a JSON object.
    4. Every item passes the field-level rules enforced by PELDRUN's
       runtime (backend/omweb/tools/catalog/schema.py):
         - id matches ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$
         - id is CANONICAL: sanitize_tool_identifier(id) == id
         - version matches semver
         - description is a non-empty string (1-500 chars)
         - download_url, when set, is https://
         - checksum_sha256, when set, is a 64-char lowercase hex digest
         - download_url and checksum_sha256 are both set, or both null
           (supply-chain integrity -- non-negotiable)
         - brand_color, when set, matches ^#[0-9A-Fa-f]{6}$
         - icon_type in {name, svg}
         - category in {execution, system, storage, network, custom}
         - safety_level in {safe, read_only, dangerous, custom}
         - stability in {experimental, beta, stable, deprecated}
         - safety_level=dangerous requires at least one install_warning
         - tags / capabilities / install_warnings / screenshots limits
         - unknown keys are rejected (the runtime tolerates them via
           extra="allow", but a typo must not silently ship)
    5. No duplicate "id" values.
    6. Reserved / shipped built-in ids are never installable.
    7. Cross-item warnings (not errors):
         - release_date is in the future
         - network permission declared without an install warning

Why the canonical-id check exists
---------------------------------
The regex alone is NOT sufficient. `sanitize_tool_identifier` in
backend/omweb/tools/registry.py collapses repeated underscores and
strips leading/trailing ones. An id like `my__tool` passes the regex
but sanitizes to `my_tool`, so catalog.py's equality guard SKIPS the
item silently -- the entry would vanish from the Store with no error
anywhere. This script replicates that function verbatim.

Why two built-in id tiers exist
-------------------------------
RESERVED_BUILTIN_IDS (registry.py) is a small hard-coded set that the
catalog loader downgrades to preview-only. The builtins/ directory
ships MORE manifests than that set contains. ToolRegistry.list_tools()
inserts every built-in first and skips any bundle whose id collides,
so a catalog bundle named after ANY shipped built-in installs
successfully on disk but can never execute. Both tiers are errors for
installable items.

Exit code
---------
    0   All checks passed.
    1   One or more checks failed. All failures are printed so the
        contributor can fix them in one pass.

Usage
-----
    python scripts/validate.py
    python scripts/validate.py --catalog path/to/catalog.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants -- must stay in lockstep with
# backend/omweb/tools/catalog/schema.py and schema/catalog.schema.json
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CATALOG_PATH = REPO_ROOT / "catalog.json"

SUPPORTED_SCHEMA_VERSIONS = {1}

TOOL_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
VERSION_PATTERN = re.compile(
    r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")
# The runtime also tolerates 3-digit hex; the catalog standardizes on
# 6 digits so every card accent renders identically across themes.
BRAND_COLOR_PATTERN = re.compile(r"^#[0-9A-Fa-f]{6}$")
DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")

ALLOWED_ICON_TYPES = {"name", "svg"}
ALLOWED_CATEGORIES = {"execution", "system", "storage", "network", "custom"}
ALLOWED_SAFETY_LEVELS = {"safe", "read_only", "dangerous", "custom"}
ALLOWED_STABILITY = {"experimental", "beta", "stable", "deprecated"}

MAX_TAGS = 20
MAX_TAG_LEN = 32
MAX_WARNINGS = 10
MAX_WARNING_LEN = 500
MAX_DESCRIPTION_LEN = 500
MAX_CAPABILITIES = 24
MAX_CAPABILITY_LEN = 48
MAX_SCREENSHOTS = 8
MAX_NAME_LEN = 120
MAX_LICENSE_LEN = 80

# Hard-coded reserved set, verbatim from
# backend/omweb/tools/registry.py::RESERVED_BUILTIN_IDS
RESERVED_BUILTIN_IDS = {
    "bash",
    "python_execute",
    "str_replace_editor",
    "web_search",
    "http_fetch",
    "ask_human",
    "terminate",
    "file_saver",
    "file_rename",
}

# Manifests shipped under backend/omweb/tools/builtins/. These are NOT
# all in RESERVED_BUILTIN_IDS, yet list_tools() still gives them
# priority over bundles -- so a same-id bundle is silently shadowed.
SHIPPED_BUILTIN_IDS = {
    "ask_human",
    "bash",
    "browser_interactive",
    "delegate_task",
    "file_ops",
    "file_saver",
    "http_fetch",
    "image_search",
    "memory_save",
    "memory_search",
    "python_execute",
    "source_control",
    "str_replace_editor",
    "terminate",
    "web_search",
}

BUILTIN_IDS = RESERVED_BUILTIN_IDS | SHIPPED_BUILTIN_IDS

ALLOWED_ROOT_KEYS = {"schema_version", "description", "updated_at", "items"}

ALLOWED_ITEM_KEYS = {
    "id",
    "name",
    "display_name",
    "description",
    "version",
    "download_url",
    "checksum_sha256",
    "brand_color",
    "icon",
    "icon_type",
    "category",
    "safety_level",
    "stability",
    "capabilities",
    "permissions",
    "tags",
    "install_warnings",
    "author",
    "author_url",
    "homepage",
    "developer",
    "repository_url",
    "license",
    "docs_url",
    "changelog_url",
    "screenshots",
    "release_date",
}

ALLOWED_DEVELOPER_KEYS = {
    "name",
    "url",
    "email",
    "avatar_url",
    "github_username",
    "verified",
}

URL_FIELDS = (
    "author_url",
    "homepage",
    "repository_url",
    "docs_url",
    "changelog_url",
)


# ---------------------------------------------------------------------------
# Registry-equivalent id normalization
# ---------------------------------------------------------------------------

def sanitize_like_registry(raw_name: str) -> str:
    """
    Replicate backend/omweb/tools/registry.py::sanitize_tool_identifier.

    Kept as a literal copy (not an import) so this script stays
    dependency-free and runnable outside the PELDRUN backend. If the
    registry function ever changes, this copy MUST be updated in the
    same commit.
    """
    clean = re.sub(r"[^a-zA-Z0-9_-]", "_", raw_name.strip())
    clean = re.sub(r"_+", "_", clean).strip("_")
    if not clean:
        clean = "custom_tool"
    return clean[:64]


# ---------------------------------------------------------------------------
# ANSI colours -- degrade gracefully on terminals without support
# ---------------------------------------------------------------------------

def _supports_colour() -> bool:
    import os
    if sys.platform == "win32":
        return "ANSICON" in os.environ or "WT_SESSION" in os.environ
    return sys.stdout.isatty()


_RED = "\033[31m" if _supports_colour() else ""
_GREEN = "\033[32m" if _supports_colour() else ""
_YELLOW = "\033[33m" if _supports_colour() else ""
_DIM = "\033[2m" if _supports_colour() else ""
_RESET = "\033[0m" if _supports_colour() else ""


# ---------------------------------------------------------------------------
# Validator
# ---------------------------------------------------------------------------

class CatalogValidator:
    """
    Accumulate every error in one pass, then report them together.

    Reporting all errors at once (rather than exiting on the first
    failure) is deliberate: a contributor who fixes one issue should
    not have to re-run the script to discover the next.
    """

    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def _err(self, message: str) -> None:
        self.errors.append(message)

    def _warn(self, message: str) -> None:
        self.warnings.append(message)

    # ------------------------------------------------------------------
    # Top-level
    # ------------------------------------------------------------------

    def validate_file(self, catalog_path: Path) -> bool:
        """Load and validate catalog.json. Returns True when it parses."""
        if not catalog_path.is_file():
            self._err(f"catalog.json not found at {catalog_path}")
            return False

        try:
            raw = catalog_path.read_text(encoding="utf-8")
        except OSError as exc:
            self._err(f"Could not read catalog.json: {exc}")
            return False

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            self._err(
                f"catalog.json is not valid JSON: {exc.msg} "
                f"(line {exc.lineno}, column {exc.colno})"
            )
            return False

        if not isinstance(payload, dict):
            self._err(
                f"catalog.json root must be a JSON object, "
                f"got {type(payload).__name__}"
            )
            return False

        self._validate_top_level(payload)
        return not self.errors

    def _validate_top_level(self, payload: dict[str, Any]) -> None:
        unknown_root = set(payload) - ALLOWED_ROOT_KEYS
        if unknown_root:
            self._err(
                f"catalog.json root has unknown key(s): "
                f"{sorted(unknown_root)}. Allowed: {sorted(ALLOWED_ROOT_KEYS)}"
            )

        version = payload.get("schema_version")
        if version is None:
            self._err("catalog.json is missing required field 'schema_version'")
        elif not isinstance(version, int) or isinstance(version, bool):
            self._err(
                f"'schema_version' must be an integer, "
                f"got {type(version).__name__}"
            )
        elif version not in SUPPORTED_SCHEMA_VERSIONS:
            self._err(
                f"Unsupported 'schema_version' {version}. "
                f"Supported: {sorted(SUPPORTED_SCHEMA_VERSIONS)}"
            )

        updated_at = payload.get("updated_at")
        if updated_at is not None and not isinstance(updated_at, str):
            self._err("'updated_at' must be an ISO-8601 string or omitted")

        items = payload.get("items")
        if items is None:
            self._err("catalog.json is missing required field 'items'")
            return
        if not isinstance(items, list):
            self._err(
                f"'items' must be a JSON array, got {type(items).__name__}"
            )
            return

        if len(items) == 0:
            self._warn(
                "catalog.json contains zero items. This is valid, but "
                "PELDRUN will render an empty Catalog tab with a "
                "'Catalog is empty' message."
            )

        seen_ids: set[str] = set()
        for index, item in enumerate(items):
            self._validate_item(item, index, seen_ids)

    # ------------------------------------------------------------------
    # Per-item
    # ------------------------------------------------------------------

    def _validate_item(
        self,
        item: Any,
        index: int,
        seen_ids: set[str],
    ) -> None:
        label = f"items[{index}]"

        if not isinstance(item, dict):
            self._err(
                f"{label} must be a JSON object, got {type(item).__name__}"
            )
            return

        # --- id ------------------------------------------------------
        raw_id = item.get("id")
        if not isinstance(raw_id, str) or not raw_id:
            self._err(f"{label}.id must be a non-empty string")
        else:
            label = f"items[{index}] (id={raw_id!r})"
            if not TOOL_ID_PATTERN.match(raw_id):
                self._err(
                    f"{label}.id must match {TOOL_ID_PATTERN.pattern}, "
                    f"got {raw_id!r}"
                )
            # The decisive check: the backend skips any id that its own
            # sanitizer would rewrite. Case and hyphens are preserved,
            # repeated/edge underscores are not.
            normalized = sanitize_like_registry(raw_id)
            if normalized != raw_id:
                self._err(
                    f"{label}.id is not canonical: PELDRUN normalizes it to "
                    f"{normalized!r} and would SKIP this item silently. "
                    f"Rename the bundle manifest id to {normalized!r} "
                    f"and use the same value here."
                )
            if raw_id in seen_ids:
                self._err(f"{label}.id is a duplicate")
            else:
                seen_ids.add(raw_id)

        unknown = set(item) - ALLOWED_ITEM_KEYS
        if unknown:
            self._err(
                f"{label} has unknown key(s): {sorted(unknown)}. "
                f"The runtime tolerates them, but a typo here means the "
                f"field never reaches the UI."
            )

        # --- name / display_name -------------------------------------
        name = item.get("name")
        if not isinstance(name, str) or not name:
            self._err(f"{label}.name must be a non-empty string")
        elif len(name) > MAX_NAME_LEN:
            self._err(
                f"{label}.name is {len(name)} characters; "
                f"max is {MAX_NAME_LEN}"
            )

        display_name = item.get("display_name")
        if display_name is not None:
            if not isinstance(display_name, str) or not display_name:
                self._err(
                    f"{label}.display_name must be a non-empty string or null"
                )
            elif len(display_name) > MAX_NAME_LEN:
                self._err(
                    f"{label}.display_name is {len(display_name)} characters; "
                    f"max is {MAX_NAME_LEN}"
                )

        # --- description ---------------------------------------------
        description = item.get("description")
        if not isinstance(description, str) or not description:
            self._err(f"{label}.description must be a non-empty string")
        elif len(description) > MAX_DESCRIPTION_LEN:
            self._err(
                f"{label}.description is {len(description)} characters; "
                f"max is {MAX_DESCRIPTION_LEN}"
            )

        # --- version -------------------------------------------------
        version = item.get("version")
        if not isinstance(version, str) or not version:
            self._err(f"{label}.version must be a non-empty string")
        elif not VERSION_PATTERN.match(version):
            self._err(
                f"{label}.version must be semver "
                f"(e.g. '1.0.0', '1.0.0-beta.1'), got {version!r}"
            )

        # --- download_url --------------------------------------------
        download_url = item.get("download_url")
        if download_url is not None:
            if not isinstance(download_url, str) or not download_url:
                self._err(
                    f"{label}.download_url must be a non-empty string or null"
                )
            elif not download_url.lower().startswith("https://"):
                self._err(
                    f"{label}.download_url must use https://, "
                    f"got {download_url!r}"
                )

        # --- checksum_sha256 -----------------------------------------
        checksum = item.get("checksum_sha256")
        if checksum is not None:
            if not isinstance(checksum, str) or not checksum:
                self._err(
                    f"{label}.checksum_sha256 must be a non-empty "
                    f"string or null"
                )
            elif not SHA256_HEX_PATTERN.match(checksum):
                self._err(
                    f"{label}.checksum_sha256 must be a 64-character "
                    f"lowercase hex digest, got {checksum!r}"
                )

        # --- integrity: both or neither -------------------------------
        has_url = isinstance(download_url, str) and bool(download_url)
        has_hash = isinstance(checksum, str) and bool(checksum)
        if has_url and not has_hash:
            self._err(
                f"{label}: download_url is set but checksum_sha256 is "
                f"missing. PELDRUN refuses to install a tool without a "
                f"published SHA-256 -- this is a supply-chain integrity "
                f"requirement."
            )
        elif has_hash and not has_url:
            self._err(
                f"{label}: checksum_sha256 is set but download_url is "
                f"missing. Either publish the ZIP and its hash together, "
                f"or set both to null for a preview-only item."
            )

        installable = has_url and has_hash

        # --- built-in id collision ------------------------------------
        if isinstance(raw_id, str) and raw_id in BUILTIN_IDS:
            if installable:
                tier = (
                    "RESERVED_BUILTIN_IDS"
                    if raw_id in RESERVED_BUILTIN_IDS
                    else "the shipped builtins/ manifests"
                )
                self._err(
                    f"{label}: id {raw_id!r} collides with a built-in tool "
                    f"({tier}). ToolRegistry.list_tools() resolves built-ins "
                    f"before bundles, so this bundle would install on disk "
                    f"but NEVER execute. Choose a distinct id."
                )
            else:
                self._warn(
                    f"{label}: id {raw_id!r} collides with a built-in tool. "
                    f"Acceptable for a preview-only entry; PELDRUN will "
                    f"force installable=false."
                )

        # --- brand_color / icon ---------------------------------------
        brand_color = item.get("brand_color")
        if brand_color is not None:
            if not isinstance(brand_color, str):
                self._err(f"{label}.brand_color must be a string or null")
            elif not BRAND_COLOR_PATTERN.match(brand_color):
                self._err(
                    f"{label}.brand_color must be a 6-digit hex string "
                    f"(e.g. '#3B82F6'), got {brand_color!r}"
                )

        icon = item.get("icon")
        if icon is not None and not isinstance(icon, str):
            self._err(f"{label}.icon must be a string or null")

        icon_type = item.get("icon_type", "name")
        if icon_type not in ALLOWED_ICON_TYPES:
            self._err(
                f"{label}.icon_type must be one of "
                f"{sorted(ALLOWED_ICON_TYPES)}, got {icon_type!r}"
            )

        # --- classification -------------------------------------------
        category = item.get("category", "custom")
        if category not in ALLOWED_CATEGORIES:
            self._err(
                f"{label}.category must be one of "
                f"{sorted(ALLOWED_CATEGORIES)}, got {category!r}"
            )

        safety_level = item.get("safety_level", "safe")
        if safety_level not in ALLOWED_SAFETY_LEVELS:
            self._err(
                f"{label}.safety_level must be one of "
                f"{sorted(ALLOWED_SAFETY_LEVELS)}, got {safety_level!r}"
            )

        stability = item.get("stability")
        if stability is not None and stability not in ALLOWED_STABILITY:
            self._err(
                f"{label}.stability must be one of "
                f"{sorted(ALLOWED_STABILITY)} or null, got {stability!r}"
            )

        # --- string arrays --------------------------------------------
        self._validate_string_array(
            item.get("tags"), label, "tags", MAX_TAGS, MAX_TAG_LEN,
            unique=True,
        )
        self._validate_string_array(
            item.get("capabilities"), label, "capabilities",
            MAX_CAPABILITIES, MAX_CAPABILITY_LEN, unique=True,
        )
        warnings_list = self._validate_string_array(
            item.get("install_warnings"), label, "install_warnings",
            MAX_WARNINGS, MAX_WARNING_LEN, unique=False,
        )
        self._validate_string_array(
            item.get("screenshots"), label, "screenshots",
            MAX_SCREENSHOTS, 2048, unique=False, https_only=True,
        )

        # --- dangerous tools must warn --------------------------------
        if safety_level == "dangerous" and not warnings_list:
            self._err(
                f"{label}: safety_level='dangerous' requires at least one "
                f"install_warnings entry. A dangerous tool must never "
                f"install without telling the user why."
            )

        # --- permissions ----------------------------------------------
        permissions = item.get("permissions")
        if permissions is not None:
            if not isinstance(permissions, dict):
                self._err(f"{label}.permissions must be a JSON object")
            elif permissions.get("network") is True and not warnings_list:
                self._warn(
                    f"{label}: permissions.network is true but "
                    f"install_warnings is empty. Consider disclosing "
                    f"outbound network access before install."
                )

        # --- publisher ------------------------------------------------
        author = item.get("author")
        if author is not None and not isinstance(author, str):
            self._err(f"{label}.author must be a string or null")

        for field in URL_FIELDS:
            value = item.get(field)
            if value is None:
                continue
            if not isinstance(value, str):
                self._err(f"{label}.{field} must be a string or null")
            elif not value.startswith(("https://", "http://")):
                self._warn(
                    f"{label}.{field} should be an http(s) URL, got {value!r}"
                )

        license_id = item.get("license")
        if license_id is not None:
            if not isinstance(license_id, str):
                self._err(f"{label}.license must be a string or null")
            elif len(license_id) > MAX_LICENSE_LEN:
                self._err(
                    f"{label}.license is {len(license_id)} characters; "
                    f"max is {MAX_LICENSE_LEN}"
                )

        developer = item.get("developer")
        if developer is not None:
            self._validate_developer(developer, label)

        # --- release_date ---------------------------------------------
        release_date = item.get("release_date")
        if release_date is not None:
            if not isinstance(release_date, str) or not DATE_PATTERN.match(
                release_date
            ):
                self._err(
                    f"{label}.release_date must be YYYY-MM-DD, "
                    f"got {release_date!r}"
                )
            else:
                try:
                    parsed = datetime.strptime(release_date, "%Y-%m-%d")
                    if parsed.date() > datetime.now(timezone.utc).date():
                        self._warn(
                            f"{label}.release_date ({release_date}) "
                            f"is in the future"
                        )
                except ValueError:
                    self._err(
                        f"{label}.release_date is not a valid date: "
                        f"{release_date!r}"
                    )

    # ------------------------------------------------------------------
    # Nested helpers
    # ------------------------------------------------------------------

    def _validate_string_array(
        self,
        value: Any,
        label: str,
        field: str,
        max_items: int,
        max_len: int,
        *,
        unique: bool,
        https_only: bool = False,
    ) -> list[str]:
        """Validate an optional array of strings. Returns the clean list."""
        if value is None:
            return []
        if not isinstance(value, list):
            self._err(f"{label}.{field} must be a JSON array")
            return []

        if len(value) > max_items:
            self._err(
                f"{label}.{field} has {len(value)} items; max is {max_items}"
            )

        seen: set[str] = set()
        clean: list[str] = []
        for i, entry in enumerate(value):
            if not isinstance(entry, str) or not entry:
                self._err(
                    f"{label}.{field}[{i}] must be a non-empty string"
                )
                continue
            if len(entry) > max_len:
                self._err(
                    f"{label}.{field}[{i}] is {len(entry)} characters; "
                    f"max is {max_len}"
                )
            if https_only and not entry.lower().startswith("https://"):
                self._err(
                    f"{label}.{field}[{i}] must be an https:// URL, "
                    f"got {entry!r}"
                )
            if unique:
                if entry in seen:
                    self._err(
                        f"{label}.{field} contains duplicate {entry!r}"
                    )
                seen.add(entry)
            clean.append(entry)
        return clean

    def _validate_developer(self, developer: Any, label: str) -> None:
        if not isinstance(developer, dict):
            self._err(f"{label}.developer must be a JSON object or null")
            return

        unknown = set(developer) - ALLOWED_DEVELOPER_KEYS
        if unknown:
            self._err(
                f"{label}.developer has unknown key(s): {sorted(unknown)}"
            )

        dev_name = developer.get("name")
        if not isinstance(dev_name, str) or not dev_name.strip():
            self._err(
                f"{label}.developer.name must be a non-empty string"
            )

        verified = developer.get("verified")
        if verified is not None and not isinstance(verified, bool):
            self._err(f"{label}.developer.verified must be a boolean")

        for field in ("url", "avatar_url"):
            value = developer.get(field)
            if value is None:
                continue
            if not isinstance(value, str):
                self._err(
                    f"{label}.developer.{field} must be a string or null"
                )
            elif not value.startswith(("https://", "http://")):
                self._warn(
                    f"{label}.developer.{field} should be an http(s) URL, "
                    f"got {value!r}"
                )

        for field in ("email", "github_username"):
            value = developer.get(field)
            if value is not None and not isinstance(value, str):
                self._err(
                    f"{label}.developer.{field} must be a string or null"
                )

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def report(self) -> int:
        """Print all warnings and errors, then return an exit code."""
        if self.warnings:
            print(f"{_YELLOW}Warnings:{_RESET}")
            for w in self.warnings:
                print(f"  {_YELLOW}~{_RESET} {w}")
            print()

        if self.errors:
            print(f"{_RED}Errors:{_RESET}")
            for e in self.errors:
                print(f"  {_RED}x{_RESET} {e}")
            print()
            print(
                f"{_RED}FAILED{_RESET}: {len(self.errors)} error(s), "
                f"{len(self.warnings)} warning(s)."
            )
            return 1

        print(
            f"{_GREEN}OK{_RESET}: catalog.json is valid "
            f"({len(self.warnings)} warning(s))."
        )
        return 0


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Validate catalog.json against PELDRUN's tool catalog rules. "
            "Run from anywhere; the script resolves the default path "
            "relative to its own location."
        )
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=DEFAULT_CATALOG_PATH,
        help=(
            f"Path to the catalog.json to validate. "
            f"Default: {DEFAULT_CATALOG_PATH}"
        ),
    )
    args = parser.parse_args(argv)

    print(f"{_DIM}Validating {args.catalog}{_RESET}")
    validator = CatalogValidator()
    validator.validate_file(args.catalog)
    return validator.report()


if __name__ == "__main__":
    sys.exit(main())