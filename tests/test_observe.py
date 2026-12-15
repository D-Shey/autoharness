import json
import subprocess

import pytest

from autoharness import scope, cli
from autoharness.env import Project, HarnessError


def test_observer(tmp_path, capsys):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init")
    source = tmp_path / "readme.md"
    source.write_text("before\n")
    git("add", "readme.md")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=t@example.org",
        "commit",
        "-m",
        "fixture",
    )
    p = Project(tmp_path)
    task = p.init_task("owner")
    task._update_info(owner="A")
    initial = scope.snapshot(p, "readme.md")
    source.write_text("after\n")
    next_rev = scope.snapshot(p, "readme.md", previous=initial["version"], diff=True)
    assert next_rev["stale"] and "+after" in next_rev["content"]
    assert cli.main(["--project", str(tmp_path), "observe", "readme.md"]) == 0
    assert p.task().info()["owner"] == "A"
    for path in ["../readme.md", ".autoharness/integrity.key", "untracked.py", ".env"]:
        with pytest.raises(HarnessError):
            scope.snapshot(p, path)


def test_observe_rejects_replaced_file(tmp_path, monkeypatch):
    file = tmp_path / "readme.md"
    file.write_text("before")

    def replace(*args, **kwargs):
        file.rename(tmp_path / "old")
        file.write_text("unexpected content")
        return subprocess.CompletedProcess(args, 0, stdout=b"abc")

    monkeypatch.setattr(scope.subprocess, "run", replace)
    with pytest.raises(HarnessError, match="replaced"):
        scope.snapshot(Project(tmp_path), file.name)


