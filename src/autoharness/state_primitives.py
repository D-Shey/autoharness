"""Shared state paths, errors, and content fingerprints without task orchestration."""
from __future__ import annotations

import fnmatch
import hashlib
import os
import subprocess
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


def _git(root: Path, *args: str, ok=(0,)) -> bytes:
    """git's output as bytes: a patch must keep its line endings to stay appliable."""
    try:
        proc = subprocess.run(["git", *args], cwd=root, capture_output=True, stdin=subprocess.DEVNULL, timeout=30)
    except subprocess.TimeoutExpired as e:
        raise HarnessError(f"git {' '.join(args)} timed out after {e.timeout}s") from e
    if proc.returncode not in ok:
        err = proc.stderr.decode("utf-8", "replace").strip()[-400:]
        raise HarnessError(f"git {' '.join(args)} failed: {err}")
    return proc.stdout


def tree_state(root: Path, base_sha: str) -> str:
    """A fingerprint of what the working tree holds for every path changed since `base_sha`. It stays
    the same when those changes are committed, and moves when any of them is edited again."""
    own = ":(exclude).autoharness"
    paths = set(p for p in _git(root, "diff", "--relative", "--name-only", "-z", base_sha, "--", ".", own)
                .decode("utf-8", "replace").split("\0") if p)
    paths |= set(p for p in _git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", ".", own)
                 .decode("utf-8", "replace").split("\0") if p and not p.endswith("/"))
    h = hashlib.sha256()
    for rel in sorted(paths):
        f = root / rel
        digest = hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else "-"
        h.update(f"{rel}\0{digest}\n".encode("utf-8"))
    return h.hexdigest()


