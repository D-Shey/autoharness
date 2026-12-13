"""Conservative, advisory regression suggestions from recorded interpreter changes."""

from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
from autoharness.env import HarnessError
import re
import sys


def describe(command: str, output: str, root: Path | None = None) -> dict:
    match = re.fullmatch(
        r"""(?:"([^"]+)"|'([^']+)'|(\S+))\s+(.+)""", command.strip(), re.S
    )
    if not match:
        return {}
    exe = next(v for v in match.groups()[:3] if v)
    if not re.fullmatch(
        r"python(?:\d+(?:\.\d+)?)?(?:\.exe)?",
        exe.replace("\\", "/").split("/")[-1],
        re.I,
    ):
        return {}
    error = re.search(
        r"""ModuleNotFoundError: No module named ['"]([\w.]+)['"]""", output
    )

    def digest(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()[:16]

    # Resolve without starting an executable supplied by a task. Preserve the virtualenv
    # directory because different virtualenvs may link to the same base executable.
    base = root or Path.cwd()
    binary = Path(exe)
    if not binary.is_absolute():
        binary = (
            base / binary
            if "/" in exe or "\\" in exe
            else Path(shutil.which(exe) or exe)
        )
    try:
        binary = binary.absolute()
        venv = binary.parent.parent / "pyvenv.cfg"
        identity = binary.stat()
        environment = (
            str(venv.resolve()) + digest(venv.read_text(encoding="utf-8"))
            if venv.is_file()
            else ""
        )
        instance = digest(
            f"{identity.st_dev}:{identity.st_ino}:{identity.st_mtime_ns}:{environment}"
        )
    except (OSError, UnicodeError):
        return {}
    return {
        "scenario": digest(match[4]),
        "interpreter": instance,
        "host_python": ".".join(map(str, sys.version_info[:3])),
        "missing": error[1] if error else None,
    }


def suggestions(runs: list[dict]) -> list[dict]:
    pending: dict[tuple, dict] = {}
    recovered: dict[tuple, dict] = {}
    for run in runs:
        context = run.get("python_context")
        if not context:
            continue
        key = (run.get("for", ""), context["scenario"], context["host_python"])
        if not run.get("passed"):
            for earlier, hint in recovered.items():
                if earlier[:3] == key:
                    hint["needs_recheck"] = True
            pending.pop(key, None)
            if context["missing"]:
                pending[key] = run
            continue
        failed = pending.pop(key, None)
        if (
            not failed
            or failed["python_context"]["interpreter"] == context["interpreter"]
        ):
            continue
        module = failed["python_context"]["missing"]
        entry = recovered.setdefault(
            (*key, module),
            {
                "component": key[0],
                "scenario": key[1],
                "host_python": key[2],
                "module": module,
                "signature": failed.get("failure_signature"),
                "pairs": [],
                "kind": "interpreter_hint",
                "lesson": f"Check sys.executable and availability of {module} in the verification environment.",
            },
        )
        entry["needs_recheck"] = False
        pair = [failed["n"], run["n"]]
        if pair not in entry["pairs"]:
            entry["pairs"].append(pair)
    for item in recovered.values():
        if len(item["pairs"]) >= 2 and not item["needs_recheck"]:
            item["kind"] = "suggest_regression_test"
    return list(recovered.values())


def history(project, context: dict) -> list[dict]:
    if not context:
        return []
    matches = []
    for path in sorted((project.state / "tasks").glob("*/task.json"), reverse=True)[
        :50
    ]:
        if not re.fullmatch(r"\d{8}-\d{6}-[a-z0-9]+", path.parent.name):
            continue
        try:
            runs = project.task(path.parent.name).info().get("runs", [])
        except (OSError, ValueError, HarnessError):
            continue
        for hint in suggestions(runs):
            if (
                hint["module"] == context.get("missing")
                and hint["scenario"] == context["scenario"]
                and hint["host_python"] == context["host_python"]
            ):
                matches.append({"task": path.parent.name, **hint})
    return matches[:3]
