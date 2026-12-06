"""Project-level error logging to `.autoharness/errors.log`."""

from __future__ import annotations

import time
from contextvars import ContextVar
from pathlib import Path

_CURRENT_PROJECT_ROOT: ContextVar[Path | None] = ContextVar("autoharness_project_root", default=None)
_CURRENT_COMMAND: ContextVar[str | None] = ContextVar("autoharness_command", default=None)
_CURRENT_TASK_ID: ContextVar[str | None] = ContextVar("autoharness_task_id", default=None)

ERRORS_LOG_NAME = "errors.log"
MAX_LOG_BYTES = 1_048_576


def set_context(
    project_root: Path | None,
    command: str | None = None,
    task_id: str | None = None,
) -> tuple[object, object, object]:
    """Bind current project root, command name, and optional task id for automatic error logging."""
    t_root = _CURRENT_PROJECT_ROOT.set(project_root)
    t_cmd = _CURRENT_COMMAND.set(command)
    t_task = _CURRENT_TASK_ID.set(task_id)
    return t_root, t_cmd, t_task


def reset_context(tokens: tuple[object, ...]) -> None:
    """Restore previous project root, command, and task id context."""
    t_root, t_cmd = tokens[0], tokens[1]
    _CURRENT_PROJECT_ROOT.reset(t_root)  # type: ignore[arg-type]
    _CURRENT_COMMAND.reset(t_cmd)  # type: ignore[arg-type]
    if len(tokens) > 2:
        _CURRENT_TASK_ID.reset(tokens[2])  # type: ignore[arg-type]


def _resolve_log_dir(project_root: Path | None) -> Path | None:
    root = project_root or _CURRENT_PROJECT_ROOT.get()
    if root is not None:
        return Path(root) / ".autoharness"
    cwd = Path.cwd()
    for base in (cwd, *cwd.parents):
        candidate = base / ".autoharness"
        if candidate.is_dir():
            return candidate
    return None


def _rotate_if_needed(log_path: Path, max_bytes: int = MAX_LOG_BYTES) -> None:
    """Rotate `errors.log` to `errors.log.1` when it exceeds `max_bytes`."""
    if max_bytes > 0 and log_path.is_file() and log_path.stat().st_size >= max_bytes:
        backup = log_path.with_name(f"{ERRORS_LOG_NAME}.1")
        log_path.replace(backup)


def log_error(
    message: str,
    *,
    project_root: Path | None = None,
    command: str | None = None,
    task_id: str | None = None,
    kind: str | None = None,
    details: str | None = None,
    max_bytes: int = MAX_LOG_BYTES,
) -> Path | None:
    """Append an error entry to `<project_root>/.autoharness/errors.log`.

    Never raises, so logging failures cannot mask or break CLI responses.
    """
    log_dir = _resolve_log_dir(project_root)
    if log_dir is None:
        return None
    cmd = command or _CURRENT_COMMAND.get() or "unknown"
    tid = task_id or _CURRENT_TASK_ID.get()
    ts = time.strftime("%Y-%m-%dT%H:%M:%S")
    tags = f"[cmd={cmd}]"
    if tid:
        tags += f" [task={tid}]"
    if kind:
        tags += f" [kind={kind}]"
    line = f"[{ts}] {tags} {message.strip()}\n"
    if details:
        indented = "\n".join(f"  {ln}" for ln in details.strip().splitlines())
        line += indented + "\n"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / ERRORS_LOG_NAME
        _rotate_if_needed(log_path, max_bytes=max_bytes)
        with log_path.open("a", encoding="utf-8") as f:
            f.write(line)
        return log_path
    except OSError:
        return None
