from autoharness.commands.briefing import _check_domains


def test_qualified_local_domain_uses_real_skill():
    domains = _check_domains(
        "storage: skill local data-model (searched: schema); audit: skill local:event-log (searched: audit)",
        [], "data-model: take, schema; event-log: take, audit", [],
        have=["data-model", "event-log"])
    assert domains == ("storage: skill local:data-model (searched: schema); "
                       "audit: skill local:event-log (searched: audit)")


def test_full_task_exposes_fields_before_discovery(tmp_path, monkeypatch, capsys):
    import json
    from autoharness import cli
    monkeypatch.setenv("AUTOHARNESS_OFFLINE", "1")
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))
    assert cli.main(["--project", str(tmp_path), "--agent", "agy", "init",
                     "Refactor parser error handling", "--mode", "full"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert list(data).index("brief_checklist") < list(data).index("discovered")
    assert "method" in data["brief_checklist"]["fields"]
    assert "--patch" in data["brief_checklist"]["retry"]


def test_stop_requires_new_verdict_for_unresolved_major(tmp_path, monkeypatch, capsys):
    import json
    from autoharness import hooks
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path))
    info = {"status": "active", "owner": "abc", "task": "refactor parser",
            "brief": {"goal": "validate"}, "reviews": [{"worst": "major"}]}
    hooks._stop_gate({}, "abc", "done", "task1", info, agy=True)
    reminder = json.loads(capsys.readouterr().out)
    assert reminder["decision"] == "continue"
    assert "fresh critic" in reminder["reason"]


def test_draft_exposes_incomplete_components_to_author(tmp_path, capsys):
    import json
    from autoharness import cli
    from autoharness.env import Project
    task = Project(tmp_path).init_task("implement parser and storage")
    task._update_info(brief={"components": "parser: input; storage: output"})
    artifact = tmp_path / "report.txt"
    artifact.write_text("Test output for both modules", encoding="utf-8")
    args = ["--project", str(tmp_path), "evidence", "add", str(artifact), "--kind", "result"]
    assert cli.main(args) == 0
    assert "Missing evidence" in json.loads(capsys.readouterr().out)["component_gaps"]
    assert task.info()["evidence"][-1]["kind"] == "result"
    tasks = [{"kind": "component", "for": c, "n": n} for n, c in enumerate(["C1", "C2"], 1)]
    checks = [{"for": "C1,C2", "passed": True}, {"for": "C2", "passed": False}]
    task._update_info(evidence=tasks, runs=checks)
    assert cli.main(args) == 0
    assert "['C2']" in json.loads(capsys.readouterr().out)["component_gaps"]
    checks.append({"for": "C2", "passed": True})
    task._update_info(runs=checks)
    assert cli.main(args) == 0
    assert "component_gaps" not in json.loads(capsys.readouterr().out)


def test_library_is_a_source_until_loaded(tmp_path, monkeypatch):
    from autoharness import agent_tools
    from autoharness.env import Project
    project = Project(tmp_path, "agy")
    task = project.init_task("parse data")
    monkeypatch.setattr(agent_tools.library, "exists", lambda name: name == "parse-data")
    for spec in ("parse-data", "local:parse-data"):
        task._update_info(brief={"domains": f"parser: skill {spec} (searched: parsing)"})
        pending = agent_tools._skills_not_installed(project, task)
        assert len(pending) == 1 and "autoharness add skill local:parse-data" in pending[0]
    directory = task.skills_dir / "parse-data"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text("# Parser")
    assert not agent_tools._skills_not_installed(project, task)


def test_missing_required_input_reminds_once_and_allows_preparation(tmp_path, monkeypatch, capsys):
    import json
    from autoharness import hooks
    from autoharness.env import Project
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path))
    project = Project(tmp_path, "agy")
    task = project.init_task("implement protocol")
    task._update_info(brief={"goal": "match specification"})
    monkeypatch.setattr(hooks.evidence, "requirements", lambda *_: {"reference": 1})
    data = {"tool_name": "Write", "tool_input": {"Path": "extract.py"}}
    for expected in (True, False):
        hooks._hook_pre_tool(data, project, "abc", "done", task.id, hooks.session_state("abc"),
                             task.info(), False, agy=True, kimi=False)
        output = capsys.readouterr().out
        if expected:
            assert "--kind reference" in json.loads(output)["reason"]
        else:
            assert not output
