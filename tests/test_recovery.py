import json
from autoharness import cli, hooks, recovery
from autoharness.env import Project


def test_repeated_recovery_is_advisory(tmp_path):
    import os
    import subprocess
    import sys
    import venv
    from pathlib import Path

    venv.create(tmp_path / "venv", with_pip=False)
    second = (
        tmp_path / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    )
    site = subprocess.check_output(
        [second, "-I", "-c", "import site;print(site.getsitepackages()[-1])"], text=True
    ).strip()
    Path(site, "fixture_module_d4b2de.py").write_text("value=42")
    runs = []
    for n in range(1, 5):
        interpreter = second if n % 2 == 0 else sys.executable
        args = ["-I", "-c", "import fixture_module_d4b2de"]
        result = subprocess.run([interpreter, *args], capture_output=True, text=True)
        assert (result.returncode == 0) == (n % 2 == 0)
        command = f'"{interpreter}" ' + " ".join(args)
        runs.append(
            {
                "n": n,
                "for": "B1",
                "passed": result.returncode == 0,
                "python_context": recovery.describe(command, result.stderr),
            }
        )
    assert recovery.suggestions(runs[:2])[0]["kind"] == "interpreter_hint"
    hints = recovery.suggestions(runs + runs)
    assert hints[0]["pairs"] == [[1, 2], [3, 4]]
    assert hints[0]["kind"] == "suggest_regression_test"
    assert str(tmp_path) not in str(hints)
    assert recovery.suggestions(runs + [runs[0]])[0]["needs_recheck"]
    project = Project(tmp_path)
    project.init_task("fixture")._update_info(runs=runs)
    context = runs[0]["python_context"]
    assert recovery.history(project, context)
    project.task()._update_info(runs=runs + [dict(runs[0], n=5)])
    assert recovery.history(project, context)[0]["needs_recheck"]
    assert not recovery.history(project, dict(context, missing="different"))
    assert recovery.describe(f'"{second.absolute()}" -V', "") == recovery.describe(
        f'"{second.relative_to(tmp_path)}" -V', "", tmp_path
    )
    runs[0]["python_context"] = recovery.describe(
        "python verify_scene.py", "AssertionError: geometry"
    )
    assert recovery.suggestions(runs[:2]) == []


def test_multiple_errors_and_patch(tmp_path, capsys):
    Project(tmp_path).init_task("update a parser")
    args = ["--project", str(tmp_path), "brief"]
    assert (
        cli.main(
            args
            + [
                "--goal",
                "parser",
                "--domains",
                "invalid",
                "--inputs",
                "file",
                "--method",
                "nothing usable; searched: test",
                "--expects",
                "output",
                "--constraints",
                "invented",
                "--gaps",
                "invalid",
                "--verify",
                "pytest",
                "--candidates",
                "none",
            ]
        )
        == 1
    )
    issues = json.loads(capsys.readouterr().out)["issues"]
    assert {i["id"] for i in issues} == {"brief.constraints", "brief.gaps", "brief.expects"}
    assert cli.main(args + ["--patch", "--constraints", "none"]) == 1
    assert [i["id"] for i in json.loads(capsys.readouterr().out)["issues"]] == [
        "brief.gaps", "brief.expects"
    ]


def test_example_always_accepted():
    for foreign in (True, False):
        for tool in ("Bash", "PowerShell"):
            text = hooks._chain_example(tool, foreign)
            assert hooks._is_autoharness_call(
                tool, {"command": text}, allow_reads=not foreign
            )
