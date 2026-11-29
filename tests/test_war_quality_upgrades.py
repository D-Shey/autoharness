from __future__ import annotations

from pathlib import Path

from autoharness import context_pruning, evidence, lessons, reviewers, runs, sentinel, verification


class _DummyTask:
    def __init__(self, runs: list[dict]) -> None:
        self._runs = runs

    def info(self) -> dict:
        return {"runs": self._runs}


def test_extract_hindsight_lessons_recovery_and_unresolved() -> None:
    task = _DummyTask([
        {"n": 1, "for": "C1", "passed": False, "exit": 1},
        {"n": 2, "for": "C1", "passed": True, "exit": 0},
        {"n": 3, "for": "C2", "passed": False, "exit": 2},
    ])
    res = lessons.extract_hindsight_lessons(task)  # type: ignore[arg-type]
    assert len(res) == 2
    by_comp = {item["component"]: item for item in res}
    assert by_comp["C1"]["kind"] == "failure_recovery"
    assert by_comp["C1"]["failed_runs"] == [1]
    assert by_comp["C1"]["recovered_run"] == 2
    assert by_comp["C2"]["kind"] == "unresolved_failure"


def test_prune_stale_runs_folds_older_entries() -> None:
    runs = [{"n": i, "for": f"C{i}", "passed": i % 2 == 0, "exit": 0, "log": "huge"} for i in range(1, 6)]
    pruned = context_pruning.prune_stale_runs(runs, keep_last_n=2)
    assert len(pruned) == 5
    assert pruned[0]["folded"] is True
    assert "log" not in pruned[0]
    assert pruned[3]["log"] == "huge"
    assert "folded" not in pruned[4]


def test_deterministic_skill_and_step_enforcement() -> None:
    caps = sentinel.detect_required_capabilities("Draw an SVG scene /skill visual-critic")
    assert "visual-critic" in caps
    assert "stencil" in caps
    res = sentinel.enforce_required_steps("Draw an SVG scene", ["build_c1"])
    assert "stencil" in res["missing"]
    assert "verify:stencil" in res["enforced_steps"]


def test_state_bound_receipt_fail_closed(tmp_path: Path) -> None:
    f = tmp_path / "scene_facts.json"
    f.write_text('{"k": 1}', encoding="utf-8")
    digest = evidence.compute_inputs_digest([f], extra={"stage": "C1"})
    receipt = {"inputs_digest": digest}
    assert evidence.verify_state_bound_receipt(receipt, [f], extra={"stage": "C1"})["valid"] is True
    f.write_text('{"k": 2}', encoding="utf-8")
    check = evidence.verify_state_bound_receipt(receipt, [f], extra={"stage": "C1"})
    assert check["valid"] is False
    assert check["reason"] == "inputs_changed"


def test_visual_artifact_verification_svg(tmp_path: Path) -> None:
    svg = tmp_path / "scene.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect id="joi" width="100" height="100"/>' + (" " * 80) + "</svg>", encoding="utf-8")
    ok = verification.verify_visual_artifact(svg, required_markers=['id="joi"'])
    assert ok["passed"] is True
    bad = verification.verify_visual_artifact(svg, required_markers=['id="missing"'])
    assert bad["passed"] is False
    assert bad["reason"] == "missing_markers"


def test_failure_capture_and_qa_handoff() -> None:
    cap = sentinel.capture_failure_context("C1", "python verify_scene.py", 1, "line1\nAssertionError: bad", ["build_c1.py"])
    assert cap["exit_code"] == 1
    assert "AssertionError" in cap["stderr_tail"]
    pkt = reviewers.build_qa_handoff_packet("C1", ["component_environment.png"], True, inputs_digest="abc123")
    assert pkt["ready_for_critic"] is True


def test_pipeline_wiring_runs_evidence_and_lessons(tmp_path: Path) -> None:
    task_dir = tmp_path / ".autoharness" / "tasks" / "t1"
    task_dir.mkdir(parents=True)
    state: dict = {"runs": [], "evidence": [], "reviews": [], "brief": {}}

    class _Proj:
        root = tmp_path

    class _Task:
        dir = task_dir
        project = _Proj()

        def info(self) -> dict:
            return state

        def _update_info(self, **kw) -> None:
            state.update(kw)

        def log(self, _msg: str) -> None:
            pass

    t = _Task()
    r1 = runs._record(t, state["runs"], 1, "python verify.py", "python", "C1", 1, False, 0.2, "AssertionError: bad color")
    assert r1["failure_capture"]["exit_code"] == 1
    assert "bad color" in r1["failure_capture"]["stderr_tail"]
    runs._record(t, state["runs"], 2, "python verify.py", "python", "C1", 0, False, 0.2, "OK")
    s = runs.summary(t)
    assert len(s["pruned_runs"]) == 2
    fr = lessons.friction(t)
    assert any("bad color" in line for line in fr)

    svg = tmp_path / "out.svg"
    svg.write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/>' + (" " * 80) + "</svg>", encoding="utf-8")
    ev = evidence.add(t, svg, "result")
    assert ev["visual_check"]["passed"] is True
    assert ev["inputs_digest"]


def test_evidence_add_runs_domain_agnostic_stencil_check(tmp_path: Path) -> None:
    import json
    task_dir = tmp_path / ".autoharness" / "tasks" / "t2"
    task_dir.mkdir(parents=True)
    stencil_file = tmp_path / "schema_stencil.json"
    stencil_file.write_text(json.dumps({"blueprint": {"type": "object", "required": ["id", "title"]}}), encoding="utf-8")
    state: dict = {
        "runs": [],
        "evidence": [{"n": 1, "kind": "stencil", "file": str(stencil_file), "media": "text"}],
        "reviews": [],
        "brief": {},
    }

    class _Proj:
        root = tmp_path

    class _Task:
        dir = task_dir
        project = _Proj()

        def info(self) -> dict:
            return state

        def _update_info(self, **kw) -> None:
            state.update(kw)

        def log(self, _msg: str) -> None:
            pass

    bad_json = tmp_path / "payload.json"
    bad_json.write_text('{"id": 1}', encoding="utf-8")
    ev = evidence.add(_Task(), bad_json, "result")
    assert ev["stencil_check"]["conforms"] is False
    assert "title" in ev["stencil_check"]["error"]
