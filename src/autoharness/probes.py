"""Deterministic hook probes. Command strings only enter PreToolUse as data."""

from __future__ import annotations

import contextlib
import hashlib
import io
import itertools
import json
from pathlib import Path
import tempfile

from autoharness import hooks
from autoharness.env import Project


def check_case(project: Project, case: dict) -> dict:
    task = project.task()
    before = task.info()
    tool, foreign = case["tool"], case["foreign"]
    command = case["separator"].join(case["segments"])
    payload = {"command": command}
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        hooks._hook_pre_tool(
            {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": payload},
            project,
            "",
            "pending",
            task.id,
            {},
            before,
            foreign,
            agy=False,
            kimi=False,
        )
    response = stream.getvalue()
    denied = bool(
        response
        and json.loads(response)["hookSpecificOutput"]["permissionDecision"] == "deny"
    )
    return {
        "words": hooks._autoharness_words(tool, payload),
        "denied": denied,
        "command": hooks._autoharness_subcommand(tool, payload),
        "unchanged": before == task.info(),
    }


def generate():
    for tool, sep, foreign, verb in itertools.product(
        ("Bash", "PowerShell"),
        ("; ", " && ", "\n", "\r\n"),
        (False, True),
        ("init", "status"),
    ):
        main = "autoharness " + verb + (" 'line\nbreak'" if verb == "init" else "")
        for prefix, suffix in [
            ([], []),
            (["git status"], []),
            ([], ["git status"]),
            (["git status"], ["git log"]),
            ([], ["echo unexpected"]),
        ]:
            yield {
                "tool": tool,
                "separator": sep,
                "foreign": foreign,
                "segments": prefix + [main] + suffix,
            }


def expected(case: dict) -> dict:
    segments = case["segments"]
    verb = next(s.split()[1] for s in segments if s.startswith("autoharness "))
    return {
        "words": [verb, "line\nbreak"] if verb == "init" else [verb],
        "command": verb,
        "unchanged": True,
        "denied": "echo unexpected" in segments
        or (case["foreign"] and (verb == "init" or len(segments) > 1)),
    }


def probe() -> dict:
    failures = []
    with tempfile.TemporaryDirectory() as folder:
        project = Project(Path(folder))
        project.init_task("fixture")._update_info(owner="owner")
        count = 0
        for case in generate():
            count += 1
            if check_case(project, case) == expected(case):
                continue
            for part in list(case["segments"]):
                if part.startswith("autoharness "):
                    continue
                smaller = case["segments"].copy()
                smaller.remove(part)
                trial = dict(case, segments=smaller)
                if check_case(project, trial) != expected(trial):
                    case = trial
            failures.append(
                {
                    "case": case,
                    "expected": expected(case),
                    "actual": check_case(project, case),
                }
            )
    return {
        "version": hashlib.sha256(Path(hooks.__file__).read_bytes()).hexdigest(),
        "checked": count,
        "failures": failures,
    }


if __name__ == "__main__":
    report = probe()
    print(json.dumps(report))
    raise SystemExit(int(bool(report["failures"])))
