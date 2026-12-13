from __future__ import annotations

from pathlib import Path

from autoharness import cli, codemap, evidence, ontology, runs, stencil, verification
from autoharness.catalog import Catalog
from autoharness.env import Project


def test_c1_ui_anti_slop_detector_and_critic_prompt(tmp_path: Path):
    slop_html = (
        '<div class="bg-clip-text text-transparent mt-[13px]">'
        '<h1>Dashboard ✨</h1>'
        '<span class="badge">New ✨</span>'
        '<button>Launch Now!</button>'
        '</div>'
    )
    res = stencil.detect_ui_slop(slop_html, "dashboard.html")
    assert res["checked"] is True and res["clean"] is False and res["slop_score"] > 0
    rules = {i["rule"] for i in res["issues"]}
    assert {"UI_NEON_GLOW", "UI_EMOJI_HEADING", "UI_SLOP_BADGE", "UI_SHOUTY_COPY", "UI_OFFGRID_SPACING"} <= rules

    clean_html = '<main class="p-6"><h1>Revenue overview</h1><button>Export CSV</button></main>'
    clean_res = stencil.detect_ui_slop(clean_html, "clean.html")
    assert clean_res["checked"] is True and clean_res["clean"] is True and clean_res["slop_score"] == 0

    # Non-UI file skipped cleanly
    assert stencil.detect_ui_slop("print('hello!')", "app.py")["checked"] is False

    # critic_prompt surfaces UI Anti-Slop audit for HTML deliverables
    assert cli.main(["--project", str(tmp_path), "--agent", "agy", "init", "build ui", "--mode", "light"]) == 0
    proj = Project(tmp_path, "agy")
    task = proj.task()
    ui_file = tmp_path / "page.html"
    ui_file.write_text(slop_html, encoding="utf-8")
    added_ev = evidence.add(task, ui_file, "result")
    assert added_ev["ui_slop"]["clean"] is False
    assert added_ev["ui_slop"]["slop_score"] > 0
    prompt = evidence.critic_prompt(Catalog.load(), task)["prompt"]
    assert "UI Anti-Slop audit (unslop)" in prompt
    assert "UI_NEON_GLOW" in prompt


def test_c2_browser_verify_guide_autoqa_gates():
    g = verification.guide("browser")
    joined = (g["brief_verify"] + " " + " ".join(g["steps"]) + " " + g["evidence"]).lower()
    assert "console" in joined and "pageerror" in joined
    assert "500" in joined
    assert "get_by_role" in joined and "get_by_test_id" in joined


def test_c3_runs_anti_mock_only_hollow_check():
    hollow_called, _ = runs.detect_hollow_check('python -c "from unittest.mock import Mock; m = Mock(); m(); assert m.called"')
    assert hollow_called is True

    hollow_assert_called, _ = runs.detect_hollow_check('python -c "from unittest.mock import Mock; m = Mock(); m(); m.assert_called()"')
    assert hollow_assert_called is True

    real_mock_with_args, _ = runs.detect_hollow_check('python -c "from unittest.mock import Mock; m = Mock(); m(42); m.assert_called_with(42)"')
    assert real_mock_with_args is False

    called_cmp, _ = runs.detect_hollow_check('python -c "from unittest.mock import Mock; m = Mock(); m(); assert m.called is True"')
    assert called_cmp is True

    sleep_chk, sleep_reason = runs.detect_hollow_check('python -c "import time; time.sleep(0.1); assert 1 == 2"')
    assert sleep_chk is True and "time.sleep" in sleep_reason


def test_docs_ontology_integrity_check_56(tmp_path: Path):
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True)
    (docs_dir / "README.md").write_text("# Docs\n- [Guide](guide.md)\n", encoding="utf-8")
    (docs_dir / "guide.md").write_text(
        "---\ntitle: Guide\n---\nSee [Missing](missing.md) and ignore `[Code](ignored.md)`.\n",
        encoding="utf-8",
    )
    (docs_dir / "orphan.md").write_text("---\ntitle: Orphan\nbroken_line\n---\nHi\n", encoding="utf-8")

    res = ontology.validate_docs_integrity(tmp_path)
    assert res["status"] == "drifted"
    assert any(x["link"] == "missing.md" for x in res["broken_md_links"])
    assert not any(x["link"] == "ignored.md" for x in res["broken_md_links"])
    assert any(x["item"] == "orphan.md" for x in res["orphan_docs"])
    assert any(x["file"] == "docs/orphan.md" for x in res["frontmatter_issues"])
    assert cli.main(["--project", str(tmp_path), "ontology", "check", "--docs"]) == 1

    # Fix all issues -> passes cleanly
    (docs_dir / "README.md").write_text("# Docs\n- [Guide](guide.md)\n- [Orphan](orphan.md)\n", encoding="utf-8")
    (docs_dir / "guide.md").write_text("---\ntitle: Guide\n---\nClean\n", encoding="utf-8")
    (docs_dir / "orphan.md").write_text("---\ntitle: Orphan\n---\nClean\n", encoding="utf-8")
    assert ontology.validate_docs_integrity(tmp_path)["status"] == "healthy"
    assert cli.main(["--project", str(tmp_path), "ontology", "init"]) == 0
    assert cli.main(["--project", str(tmp_path), "ontology", "check", "--docs"]) == 0


def test_repo_integrity_hygiene_check_57(tmp_path: Path):
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_bad.py").write_text(
        "import time, pytest\n"
        "BASE_URL = 'https://staging.example.internal/api'\n"
        "API_KEY = 'sk-real-secret-987654321'\n"
        "@pytest.mark.skip()\n"
        "def test_flaky():\n"
        "    time.sleep(2)\n",
        encoding="utf-8",
    )
    (tests_dir / "LoginTest.java").write_text(
        "@Disabled\n"
        "void testLogin() throws Exception {\n"
        "    Thread.sleep(500);\n"
        "}\n",
        encoding="utf-8",
    )
    (tests_dir / "test_clean.py").write_text(
        "import pytest\n"
        "BASE_URL = 'http://localhost:8080'\n"
        "API_KEY = 'dummy-test-token-value'\n"
        "@pytest.mark.skip(reason='waiting for backend')\n"
        "def test_ok():\n"
        "    assert True\n",
        encoding="utf-8",
    )

    issues = codemap.detect_repo_integrity(tests_dir)
    rules = {i["rule"] for i in issues}
    assert {"flaky_sleep", "unreasoned_skip", "hardcoded_env_url", "hardcoded_secret"} <= rules
    assert not any(i["file"].endswith("test_clean.py") for i in issues)
    assert cli.main(["--project", str(tmp_path), "codemap", "tests", "--check-integrity", "--fail-on-cycle"]) == 1
    assert cli.main(["--project", str(tmp_path), "codemap", "tests/test_clean.py", "--check-integrity", "--fail-on-cycle"]) == 0
