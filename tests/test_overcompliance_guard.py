"""Tests for Over-Compliance & Silent Deletion Sentinel and insight scoping."""
from __future__ import annotations

import json
import subprocess

from autoharness import cli, evidence, lessons
from autoharness.catalog import Catalog
from autoharness.env import Project


def test_silent_deletion_sentinel_detects_test_and_assertion_drops():
    patch = """diff --git a/tests/test_auth.py b/tests/test_auth.py
--- a/tests/test_auth.py
+++ b/tests/test_auth.py
@@ -1,10 +1,2 @@
-def test_removed_case():
-    assert token is not None
-    assert role == "admin"
-def test_modified_case():
+def test_modified_case():
     assert True
"""
    res = evidence.analyze_diff_residue(patch)
    # R8: existing residue_count is unchanged by silent deletions
    assert res["residue_count"] == 0
    kinds = {(d["kind"], d["symbol"]) for d in res["silent_deletions"]}
    assert ("deleted_test_function", "test_removed_case") in kinds
    assert ("deleted_test_function", "test_modified_case") not in kinds
    assert any(d["kind"] == "net_assertion_drop" for d in res["silent_deletions"])


def test_silent_deletion_sentinel_public_symbol_and_ignores_private():
    patch = """diff --git a/src/pkg/api.py b/src/pkg/api.py
--- a/src/pkg/api.py
+++ b/src/pkg/api.py
@@ -1,6 +1,1 @@
-def public_endpoint(x):
-    return x
-def _private_helper():
-    return 1
+pass
"""
    res = evidence.analyze_diff_residue(patch)
    assert res["residue_count"] == 0
    syms = {d["symbol"] for d in res["silent_deletions"] if d["kind"] == "deleted_public_symbol"}
    assert "public_endpoint" in syms
    assert "_private_helper" not in syms


def test_silent_deletion_sentinel_bulk_data_shrinkage():
    removed = "\n".join(f'-  "row_{i}": {i},' for i in range(15))
    patch = f"""diff --git a/tests/fixtures/sample.json b/tests/fixtures/sample.json
--- a/tests/fixtures/sample.json
+++ b/tests/fixtures/sample.json
@@ -1,17 +1,3 @@
 {removed}
+  "row_0": 0
"""
    res = evidence.analyze_diff_residue(patch)
    assert any(d["kind"] == "bulk_data_shrinkage" for d in res["silent_deletions"])


def test_silent_deletion_sentinel_full_file_deletion():
    patch = """diff --git a/tests/test_deleted_suite.py b/tests/test_deleted_suite.py
deleted file mode 100644
--- a/tests/test_deleted_suite.py
+++ /dev/null
@@ -1,3 +0,0 @@
-def test_critical_invariant():
-    assert 1 == 1
"""
    res = evidence.analyze_diff_residue(patch)
    kinds = {(d["kind"], d["symbol"]) for d in res["silent_deletions"]}
    assert ("deleted_test_function", "test_critical_invariant") in kinds
    assert any(d["file"] == "tests/test_deleted_suite.py" for d in res["silent_deletions"])


def test_add_diff_and_critic_prompt_surface_silent_deletions(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True, capture_output=True)

    target = root / "service.py"
    target.write_text("def exported_fn(x):\n    return x + 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=root, check=True, capture_output=True)

    target.write_text("def replacement(x):\n    return x + 2\n", encoding="utf-8")

    proj = Project(root, "claude")
    assert cli.main(["--project", str(root), "--agent", "claude", "init", "refactor service", "--mode", "full"]) == 0
    task = proj.task()
    task._update_info(brief={"goal": "refactor service", "constraints": "none", "expects": "none: simple"})

    diff_ev = evidence.add_diff(task, root)
    assert diff_ev["silent_deletion_count"] >= 1
    assert any(d["symbol"] == "exported_fn" for d in diff_ev["silent_deletions"])

    prompt = evidence.critic_prompt(Catalog.load(), task)["prompt"]
    assert "Over-Compliance & Silent Deletion Check" in prompt
    assert "Silent Deletion Sentinel" in prompt
    assert "exported_fn" in prompt


def test_lessons_relevant_project_and_generic_stem_scoping(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))

    # Foreign single-task insight
    lessons.add_insight(
        "When migrating postgres schemas, always lock alembic tables carefully",
        task_id="t1",
        project="other-proj",
    )
    # Same-project insight
    lessons.add_insight(
        "When migrating postgres schemas in myproj, preserve legacy indexes",
        task_id="t2",
        project="myproj",
    )
    # Cross-project confirmed insight (>= 2 tasks, >= 3 shared stems)
    lessons.add_insight(
        "Before pushing python changes with mypy check ruff strictly",
        task_id="t3",
        project="other-a",
    )
    lessons.add_insight(
        "Before pushing python changes with mypy check ruff strictly",
        task_id="t4",
        project="other-b",
    )
    # Generic-only overlap ("run" + "test")
    lessons.add_insight(
        "Remember to run test suites cleanly inside docker containers",
        task_id="t5",
        project="myproj",
    )

    hits = lessons.relevant("migrating postgres schemas", project="myproj")
    texts = [h["text"] for h in hits]
    assert any("preserve legacy indexes" in t for t in texts)
    assert not any("lock alembic tables" in t for t in texts)

    cross = lessons.relevant("pushing python mypy ruff changes", project="myproj")
    assert any("mypy" in h["text"] for h in cross)

    generic_only = lessons.relevant("run test", project="myproj")
    assert generic_only == []


def test_init_light_mode_skips_insights(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    lessons.add_insight(
        "When editing git branches in proj, verify merge ancestry before deleting",
        task_id="t1",
        project="proj",
    )
    ret = cli.main(["--project", str(root), "--agent", "agy", "init", "check git branches merge", "--mode", "light"])
    assert ret == 0
    out = json.loads(capsys.readouterr().out)
    assert "insights" not in out
