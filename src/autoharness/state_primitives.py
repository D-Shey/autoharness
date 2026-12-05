"""Shared state paths, errors, and content fingerprints without task orchestration."""
from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path


class HarnessError(Exception):
    pass


def home() -> Path:
    return Path(os.environ.get("AUTOHARNESS_HOME", Path.home() / ".autoharness"))


# Files a skill's own scripts or the OS create at runtime; they are not user edits.
RUNTIME_JUNK = ("__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "*.pyc", ".DS_Store", "Thumbs.db")


def _is_junk(rel: Path) -> bool:
    return any(part == pat or fnmatch.fnmatch(part, pat) for part in rel.parts for pat in RUNTIME_JUNK)


def _hash_dir(root: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file() and not _is_junk(p.relative_to(root)):
            h.update(str(p.relative_to(root)).replace("\\", "/").encode())
            h.update(p.read_bytes())
    return h.hexdigest()


