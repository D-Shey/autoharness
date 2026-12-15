import json

import pytest

from autoharness import cli
from autoharness.catalog import Catalog, local_preparation


@pytest.mark.parametrize("task, visual", [
    ("Read the API reference", False),
    ("Port a reference implementation", False),
    ("Use API reference and match reference.png", True),
    ("Draw a scene from a movie", True),
])
def test_reference_context(task, visual):
    names = {cap.name for cap, _ in Catalog.load().classify(task)}
    assert ("visual-reference" in names) == visual


@pytest.mark.parametrize("task, local", [
    ("Fix the parser. Local files only.", True),
    ("Audit files in docs/ using only local files", True),
    ("Fix tests. No downloads. Check latest online release", False),
    ("Draw a poster. No downloads", False),
    ("Fix tests", False),
    ("No network access. Apply local patch.", True),
    ("Update cross-reference links. Local files only.", True),
    ("No downloads. Check current prices.", False),
    ("Local files only. Check latest online release", False),
    ("Исправь тесты без интернета", True),
])
def test_scope(task, local):
    assert local_preparation(task, Catalog.load().classify(task)) is local


def test_local_brief_keeps_checks(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(cli, "discover", lambda *args: pytest.fail("network discovery"))
    args = ["--project", str(tmp_path), "--agent", "agy"]
    assert cli.main(args + ["init", "Fix parser tests. Local files only.", "--mode", "full"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["brief_checklist"]["preparation"] == "local"
    assert data["mode"] == "full"
    brief = ["brief", "--goal", "Fix parser", "--method", "reproduce then patch",
             "--inputs", "parser.py", "--expects", "none: specified", "--constraints", "Local files only"]
    assert cli.main(args + brief) == 1
    assert "verify" in json.loads(capsys.readouterr().out)["error"]
    assert cli.main(args + ["brief", "--patch", "--verify", "pytest"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["warnings"]
    assert not result["planned_skills"]
    artifact = tmp_path / "parser.py"
    artifact.write_text("def parse(value):\n    return int(value)\n")
    record = args + ["evidence", "add", str(artifact), "--kind", "result"]
    assert cli.main(record) == 0
    assert "optional" in json.loads(capsys.readouterr().out)["next"]
    review = args + ["review", "--by", "self", "--diff", "R1: parser preserves valid values", "--worst", "none"]
    assert cli.main(review) == 0
    hint = json.loads(capsys.readouterr().out)["next"]
    assert "autoharness teardown" in hint and "Confirm with an independent critic" not in hint
    assert result["review_policy"].startswith("optional")
    assert cli.main(args + brief + ["--verify", "pytest", "--review", "critic"]) == 0
    assert json.loads(capsys.readouterr().out)["review_policy"] == "required"
    assert cli.main(record) == 0
    assert "autoharness critic" in json.loads(capsys.readouterr().out)["next"]
    assert cli.main(review) == 0
    assert "autoharness critic" in json.loads(capsys.readouterr().out)["next"]


def test_assembly_follows_both_check_and_evidence():
    from types import SimpleNamespace
    from autoharness import evidence

    info = {"brief": {"components": "parse: validate input; save: persist data"},
            "runs": [], "evidence": []}
    task = SimpleNamespace(info=lambda: info)
    for n in (1, 2):
        cid = f"C{n}"
        info["evidence"].append({"kind": "component", "for": cid})
        assert not evidence.assembly_hint(task)
        info["runs"].append({"n": n, "for": cid, "passed": True})
    assert "Assemble" in evidence.assembly_hint(task)
    info["runs"][-1]["hollow_check"] = True
    assert not evidence.assembly_hint(task)
