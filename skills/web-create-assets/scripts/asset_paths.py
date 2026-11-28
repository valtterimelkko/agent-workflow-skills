"""Filesystem guards for assets generated from an asset plan.

Asset IDs come from the plan, which is caller-supplied input. They become
directory names and filename prefixes, so an ID containing `..`, a path
separator or an absolute path could otherwise create or overwrite files outside
the requested output directory. Validate every ID and resolve every output path
against the resolved output root before anything is created or written.
"""

from __future__ import annotations

import re
from pathlib import Path

# Slug-style IDs only: letters, digits, dot, underscore and hyphen.
ASSET_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
MAX_ASSET_ID_LENGTH = 128


def validate_asset_id(asset_id) -> str:
    """Return a safe asset ID or raise ValueError.

    Rejects empty values, non-strings, path separators, dot segments (`.`, `..`
    and anything containing `..`) and any character outside the whitelist.
    """
    if not isinstance(asset_id, str) or not asset_id:
        raise ValueError("asset id must be a non-empty string")
    if len(asset_id) > MAX_ASSET_ID_LENGTH:
        raise ValueError(
            f"asset id is too long ({len(asset_id)} > {MAX_ASSET_ID_LENGTH} characters)"
        )
    if not ASSET_ID_RE.match(asset_id):
        raise ValueError(
            f"invalid asset id {asset_id!r}: use only letters, digits, dot, "
            "underscore and hyphen (no path separators or spaces)"
        )
    if asset_id in (".", "..") or ".." in asset_id:
        raise ValueError(f"invalid asset id {asset_id!r}: dot segments are not allowed")
    return asset_id


def ensure_within_root(root, *parts) -> Path:
    """Join parts onto root and refuse anything that resolves outside root."""
    root_path = Path(root).resolve()
    candidate = root_path.joinpath(*parts)
    resolved = candidate.resolve()
    if resolved != root_path:
        try:
            resolved.relative_to(root_path)
        except ValueError:
            raise ValueError(
                f"refusing to write outside the output root: {resolved} is not under {root_path}"
            ) from None
    return candidate
