from autoharness import hooks, runs


def test_teardown_consumes_prompt_only_for_current_task(tmp_path, monkeypatch, capsys):
    from autoharness import cli
    from autoharness.env import Project
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(hooks.agents, "session_id", lambda **kw: "session")
    task = Project(tmp_path).init_task("archive old task", "light")
    hooks.set_session_state("session", state="done", task_id=task.id, prompt="old user request")
    assert cli.main(["--project", str(tmp_path), "teardown", "--force"]) == 0
    assert cli.main(["--project", str(tmp_path), "init", "new work", "--mode", "light"]) == 0
    assert not Project(tmp_path).task().info().get("prompt")
    hooks._hook_user_prompt({"prompt": "new prompt"}, Project(tmp_path), None, "session", "done",
                            None, hooks.session_state("session"), False, agy=False, kimi=False)
    assert hooks.session_state("session")["prompt"] == "new prompt"
    assert not hooks.session_state("session").get("task_id")


def test_powershell_stdin_in_windows_shell_hook(monkeypatch):
    command = "@'\n{}\n'@ | autoharness brief --args-file -"
    import os
    from types import SimpleNamespace
    monkeypatch.setattr(hooks, "os", SimpleNamespace(name="nt", environ=os.environ))
    assert hooks._without_stdin("Bash", command) == "autoharness brief --args-file -"
    assert not hooks._is_autoharness_call("Bash", {"command": command + "; bad-command"})


def test_verification_distinguishes_constants_from_measured_results(tmp_path):
    script = tmp_path / "check totals.py"
    cmd = f'python "{script}"'
    for code in ("assert [1,2] == [1,2]", "if True: assert 2+2==4", "x: int = 2; assert x==2"):
        script.write_text(code)
        assert runs.detect_hollow_check(cmd)[0]
    script.write_text("rate=7; total=rate*10; assert total == 70")
    assert runs.detect_hollow_check(cmd)[0]
    script.write_text("import math; a=math.degrees(math.atan2(4,3)); assert 50<a<60")
    assert runs.detect_hollow_check(cmd)[0]
    script.write_text("def fill(out): out.append(42)\nvalues=[]; n=fill(values); assert values == [42]")
    assert runs.detect_hollow_check(cmd) == (False, "")
    script.write_text("rate=7; rate=read_price(); assert rate * 10 == 70")
    assert runs.detect_hollow_check(cmd) == (False, "")
    script.write_text("assert 2+2 == 4; assert parse('4') == 4")
    hollow, warning = runs.detect_hollow_check(cmd)
    assert not hollow and "constant-only" in warning


def test_cached_links_share_execution_and_latest_failure_supersedes_pass(tmp_path):
    from autoharness.env import Project
    task = Project(tmp_path).init_task("check protocol")
    task._update_info(brief={"goal": "validate response"})
    cmd = 'python -c "import sys; assert sys.version_info.major == 3"'
    first = runs.run(task, cmd, purpose="B1")
    runs.run(task, cmd, purpose="B2")
    third = runs.run(task, cmd, purpose="B3")
    assert third["memoized_from"] == first["n"]
    report = runs.summary(task)
    assert (report["executions"], report["cache_hits"]) == (1, 2)
    assert report["ran"][-1]["memoized_from"] == 1
    task._update_info(reviews=[{"by": "critic", "worst": "major", "round": 1,
                                "runs_judged": {"1": "does not check"}}])
    judged = runs.summary(task)["ran"]
    assert judged[0]["not_a_check"] and not judged[1].get("not_a_check")
    task._update_info(reviews=[{"by": "critic", "worst": "major", "round": 2,
                                "runs_judged": {"1": "checks", "2": "does not check"}}])
    judged = runs.summary(task)["ran"]
    assert not judged[0].get("not_a_check") and judged[1]["not_a_check"]
    assert runs.run(task, cmd, purpose="B1")["memoized_from"] == 1
    assert "memoized_from" not in runs.run(task, cmd, purpose="B2")
    items = task.info()["runs"]
    task._update_info(runs=items + [dict(items[-1], n=6, passed=False, exit=1, **{"for": "B1"})])
    assert runs.find_memoized_run(task.info()["runs"], cmd, tmp_path) is None
    assert "B1" in runs.summary(task)["unchecked_items"]


def test_unmeasured_structure_cannot_pass(tmp_path):
    from autoharness import stencil
    template = tmp_path / "contract.json"
    target = tmp_path / "data.json"
    template.write_text("{}")
    target.write_text("{}")
    unknown = stencil.check_stencil(template, target)
    assert unknown["status"] == "inconclusive" and unknown["conforms"] is None
    template.write_text('{"type":"object","required":["version"]}')
    assert stencil.check_stencil(template, target)["conforms"] is False
    target.write_text('{"version":1}')
    result = stencil.check_stencil(template, target)
    assert result["conforms"] and result["quality_assessed"] is False


def test_disagreement_is_linked_to_same_revision(tmp_path):
    from autoharness import evidence
    from autoharness.env import Project
    task = Project(tmp_path).init_task("validate totals")
    output = tmp_path / "result.txt"
    output.write_text("Quarterly statement with measured totals")
    evidence.add(task, output, "result")
    evidence.review(task, "rounding", "minor", "self")
    verdict = evidence.review(task, "incorrect sum", "major", "critic")
    assert verdict["self_assessment_gap"]["round"] == 1
    output.write_text("Revised statement with measured totals")
    evidence.add(task, output, "result")
    verdict = evidence.review(task, "missing currency", "major", "critic")
    assert "self_assessment_gap" not in verdict


def test_corrected_check_only_replaces_matching_requirements():
    weak = {"for": "B1,B2", "passed": True, "hollow_check": True}
    fixed = {"for": "B1", "passed": True}
    assert runs.unresolved_hollow([weak, fixed]) == [weak]
    assert runs.unresolved_hollow([weak, fixed, {"for": "B2", "passed": False}]) == [weak]
    assert not runs.unresolved_hollow([weak, fixed, {"for": "B2", "passed": True}])


def test_source_stencil_never_grades_an_unrelated_component(tmp_path, capsys):
    from autoharness import cli, evidence
    from autoharness.env import Project
    task = Project(tmp_path).init_task("implement two modules")
    files = [tmp_path / f"{module}.py" for module in ("parser", "storage", "transport")]
    for f in files:
        f.write_text(f"def {f.stem}(): return 42")
    for f in files[:2]:
        assert cli.main(["--project", str(tmp_path), "stencil", "scan", str(f), "--mode", "ast"]) == 0
    assert "stencil_check" not in evidence.add(task, files[2], "component")
    first = evidence.add(task, files[0], "component")["stencil_check"]
    assert first["stencil_n"] == 1 and first["conforms"]
    files[1].write_text("def renamed(): return 1")
    second = evidence.add(task, files[1], "component")["stencil_check"]
    assert second["stencil_n"] == 2 and not second["conforms"]
