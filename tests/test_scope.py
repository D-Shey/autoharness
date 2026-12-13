import json
import subprocess

import pytest

from autoharness import scope, cli, hooks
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


def test_scope_decision():
    assert scope.risk(["docs/test.md"])["recommended"] == "light"
    assert scope.risk([])["recommended"] == "full"
    info = {"mode": "light", "risk": {"enforce": True}}
    assert scope.required_upgrade(info, ["src/autoharness/hooks.py"]) == "reviewed"
    assert (
        scope.required_upgrade({"mode": "full", "risk": info["risk"]}, ["docs/test.md"])
        is None
    )
    assert scope.required_upgrade({}, ["hooks.py"]) is None


def test_recheck_before_write(tmp_path, monkeypatch):
    project = Project(tmp_path)
    task = project.init_task("fixture")
    task._update_info(owner="A")
    monkeypatch.setattr(hooks, "my_session", lambda *args: "B")
    with pytest.raises(HarnessError, match="another agent session"):
        with hooks.write_lock(project, task):
            pytest.fail("foreign session wrote")


def test_scope_drift(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUTOHARNESS_OFFLINE", "1")
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))
    assert (
        cli.main(
            [
                "--project",
                str(tmp_path),
                "init",
                "fix a typo",
                "--mode",
                "auto",
                "--scope",
                "docs/guide.md",
                "--enforce-risk",
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    assert created["risk"]["recommended"] == "light"
    project = Project(tmp_path)
    task = project.task()
    event = {
        "tool_name": "Edit",
        "tool_input": {"file_path": "src/autoharness/hooks.py"},
    }
    hooks._hook_pre_tool(
        event,
        project,
        "",
        "done",
        task.id,
        {},
        task.info(),
        False,
        agy=False,
        kimi=False,
    )
    assert "mode reviewed" in capsys.readouterr().out
