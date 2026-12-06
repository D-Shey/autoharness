from __future__ import annotations

import argparse
import json
from pathlib import Path
import pytest

from autoharness import agent_tools, runs
from autoharness.commands import tools as cmd_tools
from autoharness.env import Project


@pytest.fixture
def gemini_project(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    return Project(root, "gemini")


def test_local_skill_prefix_matches_installed_skill(gemini_project):
    task = gemini_project.init_task("Draw SVG scene")
    skill_dir = task.skills_dir / "svg-noir"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# svg-noir\n", encoding="utf-8")
    (task.dir / "skills.lock.json").write_text(
        json.dumps({"svg-noir": {"source": "local", "added": "2026-12-05T19:00:00"}}),
        encoding="utf-8",
    )
    task._update_info(
        brief={"domains": "vector-illustration: skill local:svg-noir (searched: svg)"}
    )
    assert agent_tools._skills_not_installed(gemini_project, task) == []


def test_dir_tree_state_ignores_raster_screenshots_but_tracks_svg(gemini_project):
    svg = gemini_project.root / "scene.svg"
    svg.write_text("<svg/>", encoding="utf-8")
    before = runs._dir_tree_state(gemini_project.root)

    (gemini_project.root / "result_v1.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (gemini_project.root / "ref.jpg").write_bytes(b"\xff\xd8\xff\xe0fake")
    assert runs._dir_tree_state(gemini_project.root) == before

    svg.write_text("<svg><rect/></svg>", encoding="utf-8")
    assert runs._dir_tree_state(gemini_project.root) != before


def test_add_mcp_already_configured_skips_restart_prompt(gemini_project, capsys, monkeypatch):
    task = gemini_project.init_task("Test MCP")
    task._update_info(mode="full")

    # Pre-configure playwright in the project's .gemini/settings.json
    store = gemini_project.agent.mcp_store(gemini_project.root)
    assert store is not None
    store.add("playwright", {"command": "npx", "args": ["-y", "@playwright/mcp@0.0.82"]})

    report = {
        "name": "playwright",
        "score": 90,
        "level": "high",
        "reasons": ["curated"],
        "requires_approval": False,
        "config": {"command": "npx", "args": ["-y", "@playwright/mcp@0.0.82"]},
        "permissions": {"network": "any", "filesystem": "write-temp", "shell": False, "secrets": []},
        "source": "catalog",
    }
    monkeypatch.setattr(cmd_tools, "vet_gate", lambda t, a: None)
    monkeypatch.setattr(cmd_tools, "resolve_mcp", lambda c, n: (report, "catalog"))
    monkeypatch.setattr("autoharness.cli.resolve_mcp", lambda c, n: (report, "catalog"))
    monkeypatch.setattr(cmd_tools.egress, "check", lambda cfg, allow: {"ok": True})

    args = argparse.Namespace(
        kind="mcp", name="playwright", as_name=None, approve=False, direct=True, force=False
    )
    rc = cmd_tools.cmd_add(args, gemini_project, catalog={})
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["already_configured"] is True
    assert "without restarting" in payload["next"]
