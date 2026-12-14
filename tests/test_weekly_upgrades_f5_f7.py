"""Unit tests for F5 (#40), F6 (#41), and F7 (#42) upgrades."""
from __future__ import annotations

import json
from pathlib import Path

from autoharness import cli, config, evidence, reviewers, runs, telemetry
from autoharness.catalog import Catalog
from autoharness.env import Project


def _setup_task(tmp_path: Path):
    proj = Project(tmp_path, "claude")
    task = proj.init_task("implement multi-component pipeline", mode="full")
    task.record_brief({
        "goal": "1 build A; 2 build B",
        "domains": "core: create test-core (searched: test); checks: create test-checks (searched: test)",
        "method": "test first: https://example.com/tdd; searched: tdd",
        "inputs": "local sample",
        "expects": "format: json - standard",
        "constraints": "none",
        "verify": "pytest -q",
        "candidates": "none: stdlib",
        "gaps": "none: covered",
    })
    return proj, task


def test_f5_stagnation_detector_and_early_pivot_tabu(tmp_path: Path):
    _, task = _setup_task(tmp_path)
    r1 = runs.run(task, 'python -c "assert 1 == 2"', purpose="B1")
    assert r1["passed"] is False and r1.get("failure_signature") and not r1.get("stagnation_detected")

    r2 = runs.run(task, 'python -c "assert 1 == 2"', purpose="B1")
    assert r2["passed"] is False and r2.get("stagnation_detected") is True
    assert r2["failure_signature"] == r1["failure_signature"]

    # Zero-coverage-gain early pivot on critic round 2 + tabu_approaches memory
    res_file = tmp_path / "app.py"
    res_file.write_text("x = 1\n", encoding="utf-8")
    evidence.add(task, res_file, "result", note="r1")

    rev1 = evidence.review(
        task,
        "1. [major, fixable] parser fails on empty input",
        "major",
        by="critic",
        extra={"coverage": {"B1": "partial", "B2": "missing"}},
    )
    assert "needs_approach" not in rev1

    rev2 = evidence.review(
        task,
        "1. [major, fixable] parser fails on empty input",
        "major",
        by="critic",
        extra={"coverage": {"B1": "partial", "B2": "missing"}},
    )
    assert rev2.get("needs_approach")
    assert rev2.get("early_pivot_reason") == "zero_coverage_gain"
    assert task.info().get("tabu_approaches")

    evidence.approach(task, rev2["needs_approach"], "regex split", "AST state machine")
    prompt = evidence.critic_prompt(Catalog.load(), task)["prompt"]
    assert "Tabu Approaches" in prompt


def test_f6_harness_tax_scorecard_and_tiered_reviewer_routing(tmp_path: Path, monkeypatch):
    proj, task = _setup_task(tmp_path)
    telemetry.record(tmp_path, task.id, "init", 0, 0.25)
    telemetry.record(tmp_path, task.id, "brief", 1, 0.12)
    runs.run(task, 'python -c "import sys; assert sys.version_info.major == 3"', purpose="B1")
    runs.run(task, 'python -c "import sys; assert sys.version_info.major == 3"', purpose="B2")  # memoized

    scorecard = telemetry.compute_harness_tax(tmp_path, task.id)
    assert scorecard["cli_calls"] == 2
    assert scorecard["cli_errors"] == 1
    assert scorecard["verify_runs"] == 2
    assert scorecard["memoized_runs"] == 1

    # Tiered reviewer routing
    assert reviewers.select_reviewer_tier("vet") == "fast"
    assert reviewers.select_reviewer_tier("critic", first_round=True) == "fast"
    assert reviewers.select_reviewer_tier("critic", first_round=False) == "frontier"
    assert reviewers.select_reviewer_tier("arbiter", first_round=True, final_arbiter=True) == "frontier"

    config.set_value(config.project_path(tmp_path), "fast_reviewer_model", "gemini-flash")
    config.set_value(config.project_path(tmp_path), "frontier_reviewer_model", "claude-opus")
    monkeypatch.setattr(reviewers, "resolve_executable", lambda _a: "claude")
    p_file = tmp_path / "p.txt"
    a_file = tmp_path / "a.txt"
    p_file.write_text("review", encoding="utf-8")
    seen_argvs: list[list[str]] = []

    class _Proc:
        returncode = 0
        stdout = b"VERDICT: none\n"
        stderr = b""

    def fake_subproc(argv, **_kw):
        seen_argvs.append(list(argv))
        return _Proc()

    monkeypatch.setattr(reviewers.subprocess, "run", fake_subproc)
    reviewers.run("claude", tmp_path, p_file, a_file, tier=reviewers.select_reviewer_tier("critic", first_round=True))
    reviewers.run("claude", tmp_path, p_file, a_file, tier=reviewers.select_reviewer_tier("critic", first_round=False))
    assert "--model" in seen_argvs[0] and "gemini-flash" in seen_argvs[0]
    assert "--model" in seen_argvs[1] and "claude-opus" in seen_argvs[1]


def test_f7_scratch_quarantine_salvage_and_component_composition(tmp_path: Path, capsys):
    rc = cli.main(["--project", str(tmp_path), "--agent", "agy", "init", "build component pipeline", "--mode", "full"])
    assert rc == 0
    init_out = json.loads(capsys.readouterr().out)
    assert Path(init_out["scratch_dir"]).is_dir()

    proj = Project(tmp_path, "agy")
    task = proj.task()
    # Record a failed->passed transition so salvage extracts a hindsight lesson
    runs.run(task, 'python -c "assert 1 == 2"', purpose="C1")
    runs.run(task, 'python -c "assert 1 == 1"', purpose="C1")

    # Component composition mismatch detection (including AnnAssign exports)
    comp_a = tmp_path / "comp_a.py"
    comp_b = tmp_path / "comp_b.py"
    comp_a.write_text("LIMIT: int = 10\ndef real_fn():\n    return 1\n", encoding="utf-8")
    comp_b.write_text("from comp_a import LIMIT, missing_fn\n", encoding="utf-8")
    evidence.add(task, comp_a, "component", extra={"for": "C1"})
    evidence.add(task, comp_b, "component", extra={"for": "C2"})

    comp_res = evidence.check_component_composition(task)
    assert comp_res["checked"] is True
    assert any("missing_fn" in m for m in comp_res["mismatches"])
    assert not any("LIMIT" in m for m in comp_res["mismatches"])

    # Salvage with --force clears active lock and returns hindsight lessons
    rc_salvage = cli.main(["--project", str(tmp_path), "salvage", "--force"])
    assert rc_salvage == 0
    salv_out = json.loads(capsys.readouterr().out)
    assert salv_out["status"] == "salvaged"
    assert proj.active_id() is None
    assert len(salv_out["hindsight_lessons"]) >= 1
