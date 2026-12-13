"""Read-only project snapshots and explicit, monotone risk decisions."""

from __future__ import annotations

import difflib
import hashlib
from pathlib import Path
import subprocess

from autoharness.env import HarnessError
from autoharness.secrets import redact_secrets

LEVELS = ("light", "full", "reviewed")


def risk(paths: list[str]) -> dict:
    names = [Path(p.lower().replace("\\", "/")) for p in paths]
    if any(
        p.name
        in {
            "hooks.py",
            "env.py",
            "transactions.py",
            "scope.py",
            "lifecycle.py",
            "permissions.py",
            "agents.md",
            "cli.py",
        }
        for p in names
    ):
        return {"recommended": "reviewed", "reason": "ownership or write policy"}
    if names and all(
        p.suffix in {".md", ".rst", ".txt"}
        and (p.name.startswith("readme.") or "docs" in p.parts)
        and ".." not in p.parts
        for p in names
    ):
        return {"recommended": "light", "reason": "documentation only"}
    return {"recommended": "full", "reason": "code or unknown scope"}


def required_upgrade(info: dict, paths: list[str]) -> str | None:
    if not info.get("risk", {}).get("enforce"):
        return None
    current = info.get("profile") or info.get("mode", "full")
    needed = risk(paths)["recommended"]
    return needed if LEVELS.index(needed) > LEVELS.index(current) else None


def snapshot(
    project, name: str, *, diff: bool = False, previous: str | None = None
) -> dict:
    root = project.root.resolve()
    path = Path(name.replace("\\", "/"))
    if (
        path.anchor
        or ":" in name
        or ".." in path.parts
        or path.suffix.lower()
        not in {
            ".py",
            ".md",
            ".rst",
            ".rs",
            ".go",
            ".js",
            ".ts",
            ".tsx",
            ".css",
            ".html",
        }
        or any(
            part.startswith(".")
            or Path(part).stem.casefold() in {"credentials", "private", "secrets"}
            for part in path.parts
        )
    ):
        raise HarnessError(
            "observe requires a tracked, relative source or documentation file"
        )
    target = root / path
    import os
    import stat

    limit = 1_000_000
    if not target.is_file():
        raise HarnessError("file does not exist")
    original = target.lstat()
    if (
        target.resolve() != target
        or not stat.S_ISREG(original.st_mode)
        or original.st_size > limit
        or original.st_nlink != 1
    ):
        raise HarnessError("unsupported path, link or file size")

    def git(*args: str) -> bytes:
        try:
            proc = subprocess.run(
                ["git", *args], cwd=root, capture_output=True, timeout=10
            )
        except subprocess.TimeoutExpired as exc:
            raise HarnessError("timed out reading HEAD") from exc
        if proc.returncode:
            raise HarnessError("file must exist in HEAD")
        return proc.stdout

    task_id = project.active_id()
    blob = git("rev-parse", "--verify", "HEAD:./" + path.as_posix()).decode().strip()
    if target.resolve() != target or not os.path.samestat(original, target.lstat()):
        raise HarnessError("file replaced during observation")
    with target.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(original, opened) or opened.st_nlink != 1:
            raise HarnessError("file replaced during observation")
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise HarnessError("file too large")
        version = hashlib.sha256(raw).hexdigest()
        text = redact_secrets(raw.decode("utf-8"))
        if diff:
            if int(git("cat-file", "-s", blob)) > limit:
                raise HarnessError("HEAD blob too large")
            old = redact_secrets(git("cat-file", "blob", blob).decode("utf-8"))
            text = "".join(
                difflib.unified_diff(
                    old.splitlines(True), text.splitlines(True), "HEAD", path.as_posix()
                )
            )
        stream.seek(0)
        changed = (
            not os.path.samestat(opened, target.lstat())
            or target.resolve() != target
            or stream.read(limit + 1) != raw
            or opened.st_mtime_ns != original.st_mtime_ns
        )
    return {
        "task_id": task_id,
        "version": version,
        "content": text,
        "stale": changed
        or (previous is not None and previous != version)
        or task_id != project.active_id(),
    }


def cmd_observe(args, project, catalog):
    from autoharness.commands.common import out

    out(snapshot(project, args.path, diff=args.diff, previous=args.previous))
    return 0
