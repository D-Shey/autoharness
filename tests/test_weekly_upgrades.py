"""Unit tests for weekly radar upgrades C1-C4 (runs, codemap, evidence, briefing, discovery)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from autoharness import cli, codemap, evidence, runs
from autoharness.catalog import Catalog
from autoharness.commands import briefing, discovery
from autoharness.env import HarnessError, Project


def _setup_task(tmp_path: Path, brief_overrides: dict | None = None):
    proj = Project(tmp_path, "claude")
    task = proj.init_task("build verified module", mode="full")
    brief = {
        "goal": "1 implement core; 2 validate output",
        "domains": "core: create test-core (searched: test); checks: create test-checks (searched: test)",
        "method": "test first: https://example.com/tdd; searched: tdd",
        "inputs": "local sample",
        "expects": "format: json - standard",
        "constraints": "none",
        "verify": "pytest -q",
        "candidates": "playwright: skip, not needed",
        "gaps": "none: covered",
    }
    if brief_overrides:
        brief.update(brief_overrides)
    task.record_brief(brief)
    return proj, task


def test_c1_multi_target_for_and_fail_closed_memoization(tmp_path: Path):
    _, task = _setup_task(tmp_path)
    r1 = runs.run(task, 'python -c "import sys; assert sys.version_info.major == 3"', purpose="B1,B2")
    assert r1["passed"] is True
    assert runs.parse_purposes("b1, B2, preserve") == ["b1", "B2", "preserve"]

    summary = runs.summary(task)
    by_id = {i["id"]: i for i in summary["brief_items"]}
    assert by_id["B1"]["run"].endswith("passed")
    assert by_id["B2"]["run"].endswith("passed")

    # Identical command & tree_state hits memoization cache
    r2 = runs.run(task, 'python -c "import sys; assert sys.version_info.major == 3"', purpose="B1")
    assert r2.get("memoized_from") == r1["n"]
    assert r2["seconds"] == 0.0

    # External path, .db, quoted path with spaces, or inline open() fails closed (never memoizes)
    ext_cmd = 'python -c "import pathlib; assert True" C:\\outside\\other.db'
    assert runs.has_external_path_reference(ext_cmd, tmp_path) is True
    assert runs.find_memoized_run(task.info()["runs"], ext_cmd, tmp_path) is None
    assert runs.has_external_path_reference('python -c "open(\'/etc/passwd\')"', tmp_path) is True
    assert runs.has_external_path_reference('pytest "C:\\outside dir\\test.py"', tmp_path) is True


def test_c1_anti_hack_constant_compare_and_maintainability(tmp_path: Path):
    hollow, reason = runs.detect_hollow_check('python -c "assert 1 == 1"', root=tmp_path)
    assert hollow is True and "shallow" in reason

    bad_py = tmp_path / "messy.py"
    nested = [f"{'    ' * (i + 1)}if x > {i}:" for i in range(6)] + [f"{'    ' * 7}return x"]
    bad_py.write_text("def deep_fn(x):\n" + "\n".join(nested) + "\n", encoding="utf-8")
    findings = codemap.analyze_maintainability(bad_py, max_function_lines=5, max_nesting_depth=5)
    rules = {f["rule"] for f in findings}
    assert "OVERSIZED_FUNCTION" in rules and "EXCESSIVE_NESTING" in rules


def test_c2_critic_diet_stencil_digest_and_kv_prefix_pinning(tmp_path: Path):
    _, task = _setup_task(tmp_path)
    c1_v1 = tmp_path / "comp.py"
    c1_v1.write_text("def f():\n    return 1\n", encoding="utf-8")
    evidence.add(task, c1_v1, "component", note="v1", extra={"for": "C1"})
    c1_v1.write_text("def f():\n    return 2\n", encoding="utf-8")
    evidence.add(task, c1_v1, "component", note="v2", extra={"for": "C1"})

    big_stencil = tmp_path / "big_stencil.json"
    big_stencil.write_text(
        json.dumps({"mode": "ast", "contours": list(range(5000)), "functions": ["f"]}),
        encoding="utf-8",
    )
    evidence.add(task, big_stencil, "stencil", note="ast stencil")

    res_file = tmp_path / "out.py"
    res_file.write_text("def main():\n    return 2\n", encoding="utf-8")
    evidence.add(task, res_file, "result", note="final")

    prompt = evidence.critic_prompt(Catalog.load(), task)["prompt"]
    assert "1 superseded component draft(s) omitted" in prompt
    assert "contours: 5000 entries" in prompt
    assert len(prompt.splitlines()) < 160
    # KV-cache prefix pinning: static rules precede dynamic Result section
    assert prompt.index("Commit-Before-Critique:") < prompt.index("Result to judge:")

    # Distinct files sharing a basename under the same --for slot must NOT collide
    a_dir = tmp_path / "src" / "a"
    b_dir = tmp_path / "src" / "b"
    a_dir.mkdir(parents=True)
    b_dir.mkdir(parents=True)
    (a_dir / "utils.py").write_text("x = 1\n", encoding="utf-8")
    (b_dir / "utils.py").write_text("x = 2\n", encoding="utf-8")
    kept, _ = evidence.latest_by_slot([
        {"kind": "component", "for": "C1", "source": str(a_dir / "utils.py")},
        {"kind": "component", "for": "C1", "source": str(b_dir / "utils.py")},
    ], "component")
    assert len(kept) == 2


def test_c3_brief_patch_unicode_and_tier0_contradiction_gate(tmp_path: Path, capsys):
    proj = Project(tmp_path, "claude")
    proj.init_task("Не использовать внешние пакеты в парсере", mode="full")

    # Unicode constraint matching works for Cyrillic
    assert briefing._constraint_matches("не использовать внешние пакеты", "не использовать внешние пакеты в парсере")

    # Failed brief returns 1 and saves draft (including optional --components/--techniques); --patch restores them
    rc_fail = cli.main([
        "--project", str(tmp_path), "brief",
        "--goal", "1 parse data",
        "--domains", "layout: create test-layout (searched: test); checks: create test-checks (searched: test)",
        "--method", "https://example.com/spec; searched: spec",
        "--inputs", "sample.json",
        "--expects", "bad expects without dash",
        "--constraints", "none",
        "--verify", "pytest -q",
        "--candidates", "owner/playwright: skip, unused",
        "--gaps", "none: stdlib covers it",
        "--components", "C1: parser module - verify pytest",
        "--techniques", "strict-types: 100% typed",
    ])
    assert rc_fail == 1
    capsys.readouterr()
    assert (proj.task().dir / "brief.draft.json").is_file()

    rc = cli.main([
        "--project", str(tmp_path), "brief", "--patch",
        "--expects", "output: json - standard",
    ])
    assert rc == 0
    capsys.readouterr()
    saved_brief = proj.task().info()["brief"]
    assert saved_brief.get("components") == "C1: parser module - verify pytest"
    assert saved_brief.get("techniques") == "strict-types: 100% typed"

    # Tier-0 gate blocks critic when diff imports a `skip` package
    (tmp_path / "worker.py").write_text("import playwright\n", encoding="utf-8")
    task = proj.task()
    patch_file = tmp_path / "changes.patch"
    patch_file.write_text("diff --git a/worker.py b/worker.py\n+++ b/worker.py\n+import playwright\n", encoding="utf-8")
    task._update_info(evidence=[{
        "n": 1, "kind": "result", "file": str(patch_file), "source": str(patch_file),
        "tree_state": "dirty", "untracked": ["worker.py"], "sha256": "abc", "added": "2026-12-12T00:00:00",
    }])
    with pytest.raises(HarnessError, match="Tier-0 brief-vs-code contradiction"):
        evidence.critic_prompt(Catalog.load(), task)


def test_c4_ascii_query_canonicalization_and_local_fast_path(tmp_path: Path, monkeypatch, capsys):
    cat = Catalog.load()
    queries = discovery.discovery_queries(cat, "Найди в интернет данные через api")
    assert queries and all(q.isascii() for q in queries)

    # Local skill covering `testing` lets init skip remote discovery
    skill_dir = tmp_path / ".claude" / "skills" / "local-testing"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: local-testing\ndescription: testing helper\n---\n", encoding="utf-8")

    monkeypatch.setattr(
        discovery,
        "local_skills",
        lambda *_a, **_kw: [{"name": "local-testing", "capabilities": ["testing"]}],
    )
    monkeypatch.setattr(
        "autoharness.commands.lifecycle.local_skills",
        lambda *_a, **_kw: [{"name": "local-testing", "capabilities": ["testing"]}],
    )
    called = []
    monkeypatch.setattr("autoharness.commands.lifecycle.discover", lambda *_a, **_kw: called.append(1) or [])

    rc = cli.main(["--project", str(tmp_path), "init", "write pytest tests for parser", "--mode", "full"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert called == []
    assert out["discovered"][0]["skipped"].startswith("covered locally")


def test_c4_discovery_ttl_cache_resilience_and_concurrency():
    import threading
    from autoharness import transactions

    # Corrupt non-dict JSON returns None safely (R3)
    cfile = discovery._discovery_cache_file()
    transactions.atomic_write(cfile, b"[]")
    assert discovery._read_discovery_cache("skill:missing") is None

    # Concurrent parallel writes preserve all keys under lock (R2)
    def _writer(i: int):
        discovery._write_discovery_cache(f"skill:q{i}", {"kind": "skill", "query": f"q{i}", "results": []})

    threads = [threading.Thread(target=_writer, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for i in range(8):
        assert discovery._read_discovery_cache(f"skill:q{i}") is not None
    assert discovery._read_discovery_cache("skill:q0", ttl=-1) is None
