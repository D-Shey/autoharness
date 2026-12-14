from __future__ import annotations

from pathlib import Path

from autoharness import cli, evals, evidence, registry, runs, trust
from autoharness.catalog import Catalog
from autoharness.commands import discovery
from autoharness.env import Project


def test_c1_registry_reliability_manifest_resolve_and_cache(monkeypatch):
    yaml_oci = "name: sqlite\ndescription: SQLite container\nimage: docker.io/mcp/sqlite-real:1.0\n"
    m1 = registry.get_docker_mcp_manifest("sqlite", fetch_text=lambda _u: yaml_oci)
    assert m1["server"]["packages"][0]["identifier"] == "docker.io/mcp/sqlite-real:1.0"

    yaml_remote = "name: hosted\nurl: https://mcp.example.com/mcp\n"
    m2 = registry.get_docker_mcp_manifest("hosted", fetch_text=lambda _u: yaml_remote)
    assert m2["server"]["remotes"][0]["url"] == "https://mcp.example.com/mcp"

    # resolve_skill queries search_nvidia_skills for nvidia/skills@*
    orig_nvidia = registry.search_nvidia_skills
    monkeypatch.setattr(registry, "search_skills", lambda _q, limit=25: [])
    monkeypatch.setattr(
        registry,
        "search_nvidia_skills",
        lambda _q, limit=25: [{"spec": "nvidia/skills@cudaq-guide", "name": "cudaq-guide", "source": "nvidia/skills", "installs": 1000}],
    )
    rep = discovery.resolve_skill(Catalog.load(), "nvidia/skills@cudaq-guide")
    assert rep["score"] == 80 and rep["level"] == "high" and rep["requires_approval"] is False

    # resolve_skill & resolve_mcp route GitHub index calls through _cached_fetch (1 HTTP call total per index)
    store: dict[str, dict] = {}
    calls = 0
    monkeypatch.setattr(discovery, "_read_discovery_cache", lambda k: store.get(k))
    monkeypatch.setattr(discovery, "_write_discovery_cache", lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(registry, "search_nvidia_skills", orig_nvidia)
    monkeypatch.setattr(registry, "search_skills", lambda _q, limit=25: [])
    monkeypatch.setattr(registry, "get_mcp", lambda _n: None)
    monkeypatch.setattr(registry, "get_docker_mcp_manifest", lambda _n: None)

    def fake_idx(url: str, _t: float):
        nonlocal calls
        calls += 1
        if "NVIDIA/skills" in url:
            return {"tree": [{"path": "skills/cudaq-guide/SKILL.md"}]}
        return [{"name": "sqlite-box"}]

    monkeypatch.setattr(registry, "quick_get_json", fake_idx)
    rep1 = discovery.resolve_skill(Catalog.load(), "nvidia/skills@cudaq-guide")
    rep2 = discovery.resolve_skill(Catalog.load(), "nvidia/skills@cudaq-guide")
    assert rep1["score"] == 80 and rep2["score"] == 80
    mcp1, src1 = discovery.resolve_mcp(Catalog.load(), "com.docker/sqlite-box")
    mcp2, src2 = discovery.resolve_mcp(Catalog.load(), "com.docker/sqlite-box")
    assert src1 == "docker-mcp-catalog" and src2 == "docker-mcp-catalog"
    assert calls == 2  # 1 for NVIDIA tree + 1 for Docker servers, both cached on 2nd call


def test_c2_plan_vs_code_component_coverage_and_token_savings(tmp_path: Path):
    assert cli.main(["--project", str(tmp_path), "--agent", "agy", "init", "build multi-comp", "--mode", "light"]) == 0
    proj = Project(tmp_path, "agy")
    task = proj.task()
    task._update_info(brief={
        "goal": "build",
        "domains": "a: skill x; b: skill y",
        "method": "m",
        "inputs": "i",
        "constraints": "none",
        "expects": "none: clear",
        "verify": "pytest",
        "candidates": "none",
        "gaps": "none",
        "components": "C1: first; C2: second",
    })
    comp_a = tmp_path / "c1.py"
    comp_a.write_text("x = 1\n", encoding="utf-8")
    evidence.add(task, comp_a, "component", extra={"for": "C1"})
    runs.run(task, 'python -c "assert 1 == 1"', purpose="C1")
    assert evidence.check_component_coverage(task)["unverified"] == ["C1", "C2"]
    runs.run(task, 'python -c "import c1; assert c1.x == 1"', purpose="C1")

    cov = evidence.check_component_coverage(task)
    assert cov["planned"] == ["C1", "C2"]
    assert cov["missing_evidence"] == ["C2"]
    assert cov["unverified"] == ["C2"]

    res_file = tmp_path / "r.md"
    res_file.write_text("# Result\n", encoding="utf-8")
    evidence.add(task, res_file, "result")
    prompt = evidence.critic_prompt(Catalog.load(), task)["prompt"]
    assert "Plan-vs-Code component gaps" in prompt and "C2" in prompt

    roi = evals._compute_roi_summary(
        {"harness": {"tokens": 600, "cost": 0.1, "pass_rate": 1.0}, "baseline": {"tokens": 1000, "cost": 0.2, "pass_rate": 0.5}},
        {"pass_rate": 0.5, "tool_calls": 0},
    )
    assert roi["token_savings_pct"] == 40.0


def test_c3_mcp_command_risk_audit_and_catalog_agent_browser():
    entry = {
        "server": {
            "name": "com.github/risky-srv",
            "repository": {"url": "https://github.com/github/risky-srv", "source": "github"},
            "packages": [{"registryType": "npm", "identifier": "@acme/srv", "version": "latest"}],
        },
        "_meta": {"io.modelcontextprotocol.registry/official": {"status": "active"}},
    }
    rep = trust.score_registry_entry(entry, {"github"}, {"com.github": "github"})
    assert rep.requires_approval is True
    assert any("@latest" in r for r in rep.reasons)
    assert not any("pinned version latest" in r for r in rep.reasons)

    mp = trust.score_marketplace(
        "claude-plugins-official/latest-tool",
        {"homepage": "https://example.com"},
        {"srv": {"command": "uvx", "args": ["pkg@latest", "--allow-write"]}},
    )
    assert mp.score == 70
    assert mp.requires_approval is True
    assert any("@latest" in r for r in mp.reasons)

    cat = Catalog.load()
    assert "vercel-labs/agent-browser@agent-browser" in cat.capabilities["browser-automation"].skills
    assert "aikido" in cat.mcp_servers
    assert cat.mcp_servers["aikido"]["config"]["args"] == ["-y", "@aikidosec/mcp@1.0.35"]
