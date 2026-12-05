import json
from pathlib import Path

from autoharness.lessons import skill_roi_recommendations
from autoharness.telemetry import compute_skill_roi


def test_compute_skill_roi_and_lessons_integration(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "ah_home"))
    tasks_dir = tmp_path / ".autoharness" / "tasks"
    for idx, (skill, passed_flag, worst) in enumerate([
        ("local:svg-noir", False, "minor"),
        ("local:svg-noir", False, "minor"),
        ("local:clean-py", True, "none"),
    ], 1):
        tdir = tasks_dir / f"t{idx}"
        tdir.mkdir(parents=True)
        (tdir / "skills.lock.json").write_text(json.dumps({skill: {"version": 1}}), encoding="utf-8")
        (tdir / "task.json").write_text(
            json.dumps({
                "runs": [{"passed": passed_flag}],
                "reviews": [{"worst": worst}],
            }),
            encoding="utf-8",
        )

    ah_home = tmp_path / "ah_home"
    ah_home.mkdir(parents=True, exist_ok=True)
    (ah_home / "insights.json").write_text(
        json.dumps({"items": [{"id": "i1", "skill": "clean-py", "confirmed": 3, "text": "Use stdlib"}]}),
        encoding="utf-8",
    )
    (ah_home / "outcomes.json").write_text(
        json.dumps({"skill:svg-noir": {"used": 2, "friction": 2}}),
        encoding="utf-8",
    )

    roi = compute_skill_roi(tmp_path)
    assert roi["total_tasks_scanned"] == 3
    noir = roi["skills"]["local:svg-noir"]
    assert noir["pass_rate"] == 0.0
    assert noir["roi_verdict"] == "review_needed"

    recs = skill_roi_recommendations(tmp_path)
    actions = {r["skill"]: r for r in recs["recommendations"]}
    assert actions["local:svg-noir"]["action"] == "audit_or_refine"
    assert actions["local:svg-noir"]["outcomes"]["friction"] == 2
    assert actions["local:clean-py"]["action"] == "keep_promoted"
    assert actions["local:clean-py"]["confirmed_insights"] == 3

    # The existing lesson listing exposes these real task-derived recommendations.
    from types import SimpleNamespace
    from autoharness.commands.meta import cmd_lesson
    from autoharness.env import Project

    assert cmd_lesson(SimpleNamespace(action="list"), Project(tmp_path, "claude"), None) == 0
    listing = json.loads(capsys.readouterr().out)
    assert listing["insights"][0]["text"] == "Use stdlib"
    assert listing["skill_roi"] == recs


def test_backlog_v140_statuses_updated():
    backlog = Path("docs/BACKLOG.md").read_text(encoding="utf-8")
    assert "v1.4.0" in backlog
    for marker in ("#17.", "#24.", "#25.", "#26.", "#27.", "#28."):
        assert marker in backlog
