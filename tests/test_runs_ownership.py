import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autoharness import answers, cli, evidence, library, reviewers, runs
from conftest import TEST_DOMAINS, TEST_METHOD
from autoharness.env import Project

PY = f'"{sys.executable}"'
OK = f'{PY} -c "import json; print(42)"'
FAIL = f'{PY} -c "import sys; print(7); sys.exit(3)"'
BRIEF = ["brief", "--goal", "1 totals row added; 2 title fixed", "--inputs", "the report", "--domains", TEST_DOMAINS, "--method", TEST_METHOD, "--expects", "none: the task settles every choice", "--constraints", "none",
         "--verify", "run the tests", "--candidates", "none", "--gaps", "none: tools at hand"]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("AUTOHARNESS_HOME", str(home / ".autoharness"))
    monkeypatch.setenv("AUTOHARNESS_AGENT", "claude")
    monkeypatch.setenv("AUTOHARNESS_OFFLINE", "1")
    monkeypatch.delenv(reviewers.ENV_FLAG, raising=False)


@pytest.fixture(scope="session")
def _git_template(tmp_path_factory):
    tpl = tmp_path_factory.mktemp("git_template")
    run = lambda *a: subprocess.run(["git", *a], cwd=tpl, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    run("config", "maintenance.auto", "false")
    (tpl / "a.py").write_text("x = 1\n", "utf-8")
    run("add", "a.py")
    run("commit", "-qm", "init")
    return tpl


@pytest.fixture
def project(tmp_path, _git_template):
    root = tmp_path / "project"
    shutil.copytree(_git_template, root, ignore=shutil.ignore_patterns("*.lock"))
    git = lambda *a: subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)  # noqa: E731
    p = Project(root, "claude")
    p.git = git
    return p


def ah(capsys, project, *argv):
    code = cli.main(["--project", str(project.root), *argv])
    return code, json.loads(capsys.readouterr().out)


def briefed(capsys, project, *extra):
    ah(capsys, project, "init", "fix the quarterly report")
    code, res = ah(capsys, project, *BRIEF, *extra)
    assert code == 0, res
    return res


# --- verify run: autoharness runs the check and binds it to the code ---------------------

def test_verify_run_decides_by_exit_code_and_keeps_the_output(project, capsys):
    ah(capsys, project, "init", "fix the quarterly report")
    code, res = ah(capsys, project, "verify", "run", OK)
    assert code == 1 and "brief first" in res["error"]   # a check before the brief would open the gate
    ah(capsys, project, *BRIEF)
    code, res = ah(capsys, project, "verify", "run", OK, "--name", "tests", "--for", "B1")
    assert code == 0 and res["status"] == "passed" and res["run"]["exit"] == 0 and "42" in res["run"]["tail"]
    assert res["run"]["fingerprint"]["base_sha"] and "42" in Path(res["run"]["log"]).read_text("utf-8")
    code, res = ah(capsys, project, "verify", "run", FAIL)
    assert code == 1 and res["status"] == "failed" and res["run"]["exit"] == 3 and not res["run"]["passed"]
    assert [r["passed"] for r in project.task().info()["runs"]] == [True, False]


def test_a_run_goes_stale_when_the_code_changes_but_not_when_it_is_committed(project, capsys):
    briefed(capsys, project)
    (project.root / "a.py").write_text("x = 2\n", "utf-8")
    ah(capsys, project, "verify", "run", OK)
    item = project.task().info()["runs"][-1]
    assert runs.is_fresh(item, project.root) is True
    project.git("commit", "-qam", "change")
    assert runs.is_fresh(item, project.root) is True     # same code, now committed
    (project.root / "b.py").write_text("y = 1\n", "utf-8")
    assert runs.is_fresh(item, project.root) is False    # a new file the run never saw
    (project.root / "b.py").unlink()
    (project.root / "a.py").write_text("x = 3\n", "utf-8")
    assert runs.is_fresh(item, project.root) is False


def test_the_project_lock_is_free_while_a_check_runs(project, capsys):
    briefed(capsys, project)
    nested = f'{PY} -m autoharness --project "{project.root}" status'
    code, res = ah(capsys, project, "verify", "run", nested, "--timeout", "25")
    assert code == 0 and '"task"' in Path(res["run"]["log"]).read_text("utf-8"), res["run"]["tail"]


def test_verify_record_and_guide_still_take_a_kind(project, capsys):
    code, res = ah(capsys, project, "verify", "guide", "browser")
    assert code == 0 and "brief_verify" in res
    code, res = ah(capsys, project, "verify", "guide", "pytest -q")
    assert code == 1 and "takes one kind" in res["error"]


def test_check_run_records_the_arbiter_check_by_exit_code(project, capsys):
    briefed(capsys, project)
    task = project.task()
    task._update_info(arbitrations=[{"n": 1, "verdict": "fix", "after_round": 0, "part": "totals", "check": "c"}])
    code, res = ah(capsys, project, "check", "--run", FAIL, "--pass", "yes")
    assert code == 1 and "exit code decides" in res["error"]
    code, res = ah(capsys, project, "check")
    assert code == 1 and "--run" in res["error"]
    code, res = ah(capsys, project, "check", "--run", FAIL)
    checked = res["arbitration"]["checked"]
    assert code == 0 and checked["passed"] is False and checked["run"] == 1 and "exited 3" in checked["result"]
    assert task.info()["runs"][0]["for"] == "arbiter"


# --- brief --preserve: a regression check before teardown ---------------------------------

def test_preserve_needs_a_fresh_passing_regression_run_before_teardown(project, capsys):
    res = briefed(capsys, project, "--preserve", "existing exports keep working")
    assert "--for preserve" in res["next"] and "P1: existing exports keep working" in res["brief_items"]
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and any("verify run" in p for p in res["problems"])
    ah(capsys, project, "verify", "run", FAIL, "--for", "preserve")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and any("failed" in p for p in res["problems"])
    ah(capsys, project, "verify", "run", OK, "--for", "preserve")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and any("hollow check" in p for p in res["problems"])
    regression = f'{PY} -c "import json; assert json.loads(json.dumps([42])) == [42]"'
    ah(capsys, project, "verify", "run", regression, "--for", "preserve")
    (project.root / "a.py").write_text("x = 5\n", "utf-8")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and any("older version" in p for p in res["problems"])
    ah(capsys, project, "verify", "run", regression, "--for", "preserve")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and res["status"] == "lessons"
    assert any("check for preserve failed 1 time(s) before" in line for line in res["lessons"])
    code, res = ah(capsys, project, "teardown")
    assert code == 0, res


def test_brief_items_split_the_goal_and_what_to_preserve():
    items = runs.brief_items({"goal": "Quality: 1 totals row; 2 title fixed", "preserve": "exports\nimports"})
    assert [(i["id"], i["text"]) for i in items] == [
        ("B1", "Quality"), ("B2", "totals row"), ("B3", "title fixed"), ("P1", "exports"), ("P2", "imports")]
    assert runs.brief_items({"goal": "one thing; with a semicolon"}) == [{"id": "B1", "text": "one thing; with a semicolon"}]
    texts = lambda goal: [i["text"] for i in runs.brief_items({"goal": goal})]  # noqa: E731
    assert texts("1. retry up to 3. Then log it 2. report it") == ["retry up to 3. Then log it", "report it"]
    assert texts("keep 2 copies; 1 a; 2 b") == ["keep 2 copies", "a", "b"]
    assert texts("1) a\n2) b") == ["a", "b"]


# --- the honest summary at teardown -------------------------------------------------------

def test_teardown_says_what_was_run_reported_or_never_checked(project, capsys, tmp_path):
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    report = tmp_path / "check.log"
    report.write_text("all fine", "utf-8")
    ah(capsys, project, "verify", "record", "logs", "--passed", "yes", "--evidence", str(report))
    (project.root / "a.py").write_text("x = 9\n", "utf-8")   # the run is now on older code
    code, res = ah(capsys, project, "teardown")
    checked = res["checked"]
    assert code == 0 and checked["ran"][0]["code"] == "stale" and checked["ran"][0]["passed"]
    assert checked["reported_only"] and "verify record logs" in checked["reported_only"][0]
    assert checked["unchecked_items"] == ["B1", "B2"]     # B1's only run is stale
    assert "never checked: B1, B2" in res["next"]


# --- the critic: a verdict per brief item, and unrequested work ---------------------------

def critic_ready(capsys, project, tmp_path):
    briefed(capsys, project, "--review", "critic")
    (tmp_path / "report.md").write_text("# Q3\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(tmp_path / "report.md"), "--kind", "result")


COVERED = ("1. title still says Q2 (major, fixable)\n\n## Brief coverage\nB1: met - totals row in line 4\n"
           "B2: missing - title unchanged\n\n## Unrequested\n- reformatted the whole table\n\n"
           "## Previous review\n- none\n\nVERDICT: major\n")


def test_the_critic_judges_each_brief_item_and_names_unrequested_work(project, capsys, tmp_path):
    critic_ready(capsys, project, tmp_path)
    code, res = ah(capsys, project, "critic")
    assert "B1: totals row added" in res["prompt"] and "B2: title fixed" in res["prompt"]
    assert '"Brief coverage"' in res["prompt"] and '"Unrequested"' in res["prompt"]
    assert res["prompt"].index('"Brief coverage"') < res["prompt"].index("VERDICT: blocker | major | minor | none")
    f = tmp_path / "a.txt"
    f.write_text(f"ANSWER-ID: {res['answer_id']}\n{COVERED}", "utf-8")
    code, res = ah(capsys, project, "review", "--answer-file", str(f))
    review = res["review"]
    assert code == 0 and review["coverage"] == {"B1": "met", "B2": "missing"}
    assert review["unrequested"] == "- reformatted the whole table"
    assert review["diff"] == "1. title still says Q2 (major, fixable)"   # the sections are not points
    assert "B2 missing" in res["next"] and "unrequested" in res["next"]
    assert runs.summary(project.task())["unchecked_items"] == ["B2"]


def test_a_run_the_critic_finds_empty_no_longer_counts_for_its_item(project, capsys, tmp_path):
    critic_ready(capsys, project, tmp_path)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    ah(capsys, project, "verify", "run", OK, "--for", "B2")
    code, res = ah(capsys, project, "critic")
    assert "#1 for B1" in res["prompt"] and '"Runs"' in res["prompt"]
    f = tmp_path / "a.txt"
    f.write_text(f"ANSWER-ID: {res['answer_id']}\n1. title still says Q2 (major, fixable)\n\n## Runs\n"
                 "#1: does not check - it only prints 42\n#2: checks\n\n## Brief coverage\nB1: partial - x\n"
                 "B2: partial - y\n\nVERDICT: major\n", "utf-8")
    code, res = ah(capsys, project, "review", "--answer-file", str(f))
    assert res["review"]["runs_judged"] == {"1": "does not check", "2": "checks"}
    assert "#1 do not check" in res["next"] and res["review"]["diff"] == "1. title still says Q2 (major, fixable)"
    summary = runs.summary(project.task())
    assert summary["unchecked_items"] == ["B1"]
    assert summary["brief_items"][0]["run"] == "run #1 not a check, says the critic"


def test_for_must_name_a_brief_item(project, capsys):
    briefed(capsys, project)
    code, res = ah(capsys, project, "verify", "run", OK, "--for", "B9")
    assert code == 1 and "B1, B2" in res["error"]
    code, res = ah(capsys, project, "verify", "run", OK, "--for", "b2")
    assert code == 0 and res["run"]["for"] == "B2"
    code, res = ah(capsys, project, "verify", "run", OK, "--passed", "yes")
    assert code == 1 and "exit code" in res["error"]


def test_a_critics_item_verdicts_go_stale_with_the_diff_it_judged(project, capsys, tmp_path):
    briefed(capsys, project, "--review", "critic")
    (project.root / "a.py").write_text("x = 2\n", "utf-8")
    ah(capsys, project, "evidence", "diff")
    code, res = ah(capsys, project, "critic")
    f = tmp_path / "a.txt"
    f.write_text(f"ANSWER-ID: {res['answer_id']}\nNo differences.\n\n## Brief coverage\nB1: met - x\nB2: met - y\n\n"
                 "VERDICT: none\n", "utf-8")
    assert ah(capsys, project, "review", "--answer-file", str(f))[0] == 0
    assert runs.summary(project.task())["unchecked_items"] == []
    (project.root / "a.py").write_text("x = 3\n", "utf-8")
    summary = runs.summary(project.task())
    assert summary["unchecked_items"] == ["B1", "B2"] and summary["brief_items"][0]["critic"] == "met (stale)"


def test_answer_sections_are_optional_and_none_means_none(project, capsys, tmp_path):
    critic_ready(capsys, project, tmp_path)
    task = project.task()
    nonce = answers.issue(task, "critic", "result #1")
    f = tmp_path / "a.txt"
    f.write_text(f"ANSWER-ID: {nonce}\n1. a (minor)\n\nUnrequested: none\n\nVERDICT: minor\n", "utf-8")
    answer = answers.read(task, f, "critic", "result #1")
    assert answer["items"] == ["a (minor)"] and answer["unrequested"] == "" and answer["coverage"] == {}


def test_critic_run_starts_the_reviewer_and_records_its_answer(project, capsys, tmp_path, monkeypatch):
    critic_ready(capsys, project, tmp_path)
    seen = {}

    def fake(agent, root, prompt_file, answer_file, timeout, answer_id):
        prompt = Path(prompt_file).read_text("utf-8")
        seen.update(agent=agent, root=root)
        nonce = prompt.rsplit("ANSWER-ID: ", 1)[1].strip()
        assert nonce == answer_id
        answer_file.write_text(f"ANSWER-ID: {nonce}\n1. typo (minor)\nVERDICT: minor\n", "utf-8")
        return answer_file.read_text("utf-8")

    monkeypatch.setattr(reviewers, "run", fake)
    code, res = ah(capsys, project, "critic", "--run", "codex")
    assert code == 0 and seen == {"agent": "codex", "root": project.root}
    assert res["review"]["by"] == "critic" and res["review"]["ran"] == "codex" and res["review"]["worst"] == "minor"
    assert res["review"]["answer_id"]
    code, res = ah(capsys, project, "teardown")
    assert code == 0 and res["checked"]["critic"][0]["answer"] == "run by autoharness: codex"
    code = cli.main(["--project", str(project.root), "critic", "--run", "claude", "--dispute", "x"])
    assert code == 1


def test_reviewer_commands_are_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewers.shutil, "which", lambda name: f"/bin/{name}")
    prompt = tmp_path / "p.txt"
    prompt.write_text("judge it", "utf-8")
    argv, stdin = reviewers.command("claude", tmp_path, prompt, tmp_path / "a.txt")
    assert "-p" in argv and argv[argv.index("--tools") + 1] == "Read,Grep,Glob" and stdin == "judge it"
    assert "--strict-mcp-config" in argv
    assert "bypassPermissions" not in argv and "--dangerously-skip-permissions" not in argv
    argv, stdin = reviewers.command("codex", tmp_path, prompt, tmp_path / "a.txt")
    assert argv[argv.index("--sandbox") + 1] == "read-only" and argv[-1] == "-" and stdin == "judge it"
    argv, stdin = reviewers.command("agy", tmp_path, prompt, tmp_path / "a.txt")
    assert "--sandbox" in argv and argv[argv.index("--mode") + 1] == "plan" and str(prompt) in argv[2]
    argv, stdin = reviewers.command("agent", tmp_path, prompt, tmp_path / "a.txt")
    assert "--trust" in argv and argv[argv.index("--mode") + 1] == "plan" and str(prompt) in argv[2]
    argv, stdin = reviewers.command("cursor", tmp_path, prompt, tmp_path / "a.txt")
    assert "--trust" in argv and argv[argv.index("--mode") + 1] == "plan" and str(prompt) in argv[2]
    monkeypatch.setattr(reviewers.shutil, "which", lambda name: None)
    with pytest.raises(Exception, match="not on PATH"):
        reviewers.command("claude", tmp_path, prompt, tmp_path / "a.txt")


def test_reviewer_run_strips_the_authors_session(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw["env"])
        return subprocess.CompletedProcess(argv, 0, b"ANSWER-ID: ah-0\nVERDICT: none\n", b"")

    monkeypatch.setattr(reviewers.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(reviewers.subprocess, "run", fake_run)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "author")
    prompt = tmp_path / "p.txt"
    prompt.write_text("judge it", "utf-8")
    text = reviewers.run("claude", tmp_path, prompt, tmp_path / "a.txt")
    assert "VERDICT: none" in text and (tmp_path / "a.txt").read_text("utf-8").startswith("ANSWER-ID")
    assert seen[reviewers.ENV_FLAG] == "1" and "CLAUDECODE" not in seen and "CLAUDE_CODE_SESSION_ID" not in seen


def test_version_prints_the_package_version(capsys):
    from autoharness import __version__
    with pytest.raises(SystemExit) as done:
        cli.main(["--version"])
    assert done.value.code == 0 and capsys.readouterr().out.strip() == f"autoharness {__version__}"


def test_a_reviewer_without_a_login_is_named_as_such(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewers.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(reviewers.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, b"Not logged in - Please run /login\n", b""))
    prompt = tmp_path / "p.txt"
    prompt.write_text("judge it", "utf-8")
    with pytest.raises(Exception, match="not logged in here.*child processes"):
        reviewers.run("claude", tmp_path, prompt, tmp_path / "a.txt")


def test_critic_run_that_cannot_start_points_to_a_subagent(project, capsys, monkeypatch):
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    (project.root / "out.txt").write_text("result\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(project.root / "out.txt"), "--kind", "result")
    monkeypatch.setattr(reviewers, "run", lambda *a, **k: (_ for _ in ()).throw(reviewers.HarnessError("no login")))
    code, res = ah(capsys, project, "critic", "--run", "claude")
    assert code == 1 and res["error"] == "no login" and "fresh subagent" in res["next"]


def test_a_code_critic_checks_an_interface_the_task_left_open(project, capsys):
    from autoharness import evidence
    from autoharness.catalog import Catalog
    briefed(capsys, project)
    (project.root / "out.txt").write_text("result\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(project.root / "out.txt"), "--kind", "result")
    prompt = evidence.critic_prompt(Catalog.load(), project.task())["prompt"]
    assert "the author's own guess" in prompt and "major difference" in prompt


# --- the task belongs to the session that started it -------------------------------------

def test_another_session_can_neither_change_nor_end_the_task_until_it_claims_it(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    assert project.task().info()["owner"] == "owner-1"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "other-2")
    for argv in (["teardown"], ["init", "another task"], ["verify", "run", OK], ["mode", "reviewed"]):
        code, res = ah(capsys, project, *argv)
        assert code == 1 and "belongs to another agent session (owner-1)" in res["error"], argv
        assert "autoharness claim other-2" in res["error"]
    code, res = ah(capsys, project, "status")
    assert code == 0 and res["task"]["owner"] == "owner-1"
    code, res = ah(capsys, project, "claim", "--reason", "the first session is gone")
    assert code == 0 and res["previous_owner"] == "owner-1" and res["owner"] == "other-2"
    assert ah(capsys, project, "verify", "run", OK)[0] == 0
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and "(other-2)" in res["error"]
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert ah(capsys, project, "teardown")[0] == 0   # the user's own terminal is not an agent session


def hook(capsys, monkeypatch, project, event):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert cli.main(["--project", str(project.root), "hook"]) == 0
    raw = capsys.readouterr().out
    return json.loads(raw) if raw.strip() else None


def denied(res):
    return res and res["hookSpecificOutput"].get("permissionDecision") == "deny"


def test_hook_hands_another_session_the_task_and_keeps_it_gated(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "other-2", "prompt": "please refactor the module"}
    res = hook(capsys, monkeypatch, project, prompt)
    ctx = res["hookSpecificOutput"]["additionalContext"]
    assert "belongs to another agent session (owner-1)" in ctx and "fix the quarterly report" in ctx
    assert "autoharness claim other-2" in ctx and "brief:" in ctx
    assert hook(capsys, monkeypatch, project, prompt) is None   # told once per task
    write = {"hook_event_name": "PreToolUse", "session_id": "other-2", "tool_name": "Write", "tool_input": {}}
    res = hook(capsys, monkeypatch, project, write)
    assert denied(res) and "owner-1" in res["hookSpecificOutput"]["permissionDecisionReason"]
    for command, blocked in (("autoharness teardown", True), ("autoharness --agent claude init 'x y'", True),
                             ("autoharness status", False), ("autoharness claim other-2", False)):
        call = {"hook_event_name": "PreToolUse", "session_id": "other-2", "tool_name": "Bash",
                "tool_input": {"command": command}}
        assert bool(denied(hook(capsys, monkeypatch, project, call))) is blocked, command
    owner = dict(write, session_id="owner-1")
    assert hook(capsys, monkeypatch, project, owner) is None
    project.task()._update_info(owner="other-2")             # claimed
    assert hook(capsys, monkeypatch, project, write) is None


def test_an_abandoned_task_of_another_session_does_not_hold_its_tools(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    write = {"hook_event_name": "PreToolUse", "session_id": "other-2", "tool_name": "Write", "tool_input": {}}
    assert denied(hook(capsys, monkeypatch, project, write))
    old = time.time() - (cli.STALE_HOURS + 1) * 3600
    for f in ("harness.md", "task.json"):
        os.utime(project.task().dir / f, (old, old))
    prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "other-3", "prompt": "please refactor the module"}
    ctx = hook(capsys, monkeypatch, project, prompt)["hookSpecificOutput"]["additionalContext"]
    assert "looks abandoned" in ctx and "does not hold this session's tools" in ctx
    assert hook(capsys, monkeypatch, project, write) is None
    teardown = {"hook_event_name": "PreToolUse", "session_id": "other-2", "tool_name": "Bash",
                "tool_input": {"command": "autoharness teardown"}}
    assert denied(hook(capsys, monkeypatch, project, teardown))   # its own commands still need a claim


def test_hook_leaves_alone_only_the_reviewer_of_a_pending_prompt(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    nonce = answers.issue(project.task(), "critic", "result #1")
    call = {"hook_event_name": "PreToolUse", "session_id": "reviewer", "tool_name": "Bash",
            "tool_input": {"command": "npm install"}}
    hook(capsys, monkeypatch, project, dict(call, hook_event_name="UserPromptSubmit", prompt="judge this work now"))
    for flag, passes in (("1", False), ("ah-000000000000", False), (nonce, True)):
        monkeypatch.setenv(reviewers.ENV_FLAG, flag)
        assert (hook(capsys, monkeypatch, project, call) is None) is passes, flag
    answers.issue(project.task(), "critic", "result #1")    # a newer prompt retires the old id
    assert denied(hook(capsys, monkeypatch, project, call))


def test_tasks_without_an_owner_keep_the_old_gate(project, capsys, monkeypatch):
    briefed(capsys, project)
    assert "owner" not in project.task().info()
    write = {"hook_event_name": "PreToolUse", "session_id": "any", "tool_name": "Write", "tool_input": {}}
    assert hook(capsys, monkeypatch, project, write) is None


def test_verify_run_takes_the_command_from_an_args_file(project, capsys, tmp_path):
    briefed(capsys, project)
    spec = tmp_path / "cmd.json"
    spec.write_text(json.dumps({"command": 'python -c "import json; print(1)"'}), "utf-8")
    code, res = ah(capsys, project, "verify", "run", "--args-file", str(spec))
    assert code == 0 and res["run"]["passed"]


def test_verify_run_explains_a_command_the_shell_split(project, capsys):
    briefed(capsys, project)
    code, res = ah(capsys, project, "verify", "run", "python", "-c", "print(1)")
    assert code == 1 and "in pieces" in res["error"] and "--args-file" in res["error"]


# --- fixes from a long visual task's report ------------------------------------------------

def test_severity_labels_alone_do_not_make_two_points_the_same():
    from autoharness import evidence
    assert not evidence.same_problem("hair too dark - severity: major, fixable: yes",
                                     "sky gradient banding - severity: major, fixable: yes")
    assert evidence.same_problem("hair too dark - severity: major, fixable: yes",
                                 "hair still too dark at the crown (major, fixable)")


def test_light_mode_on_a_visual_task_is_raised_to_full(project, capsys):
    task = "draw a picture of the film scene matching the reference image"
    code, res = ah(capsys, project, "init", task, "--mode", "light")
    assert code == 0 and project.task().info()["mode"] == "full"   # light is for chores, not work to match


def test_args_file_from_stdin(project, capsys, monkeypatch):
    ah(capsys, project, "init", "fix the quarterly report")
    data = {"goal": "1 totals row added", "inputs": "the report", "constraints": "none", "verify": "tests",
            "candidates": "none", "gaps": "none: tools at hand", "domains": TEST_DOMAINS, "method": TEST_METHOD,
            "expects": "none: the task settles every choice"}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(data).encode("utf-8"))))
    code, res = ah(capsys, project, "brief", "--args-file", "-")
    assert code == 0, res
    assert project.task().info()["brief"]["goal"] == "1 totals row added"


def test_many_blocking_critic_rounds_stop_to_ask_the_user(project, capsys):
    from autoharness import evidence
    briefed(capsys, project)
    words = ["sky", "rain", "neon", "bridge", "coat", "hair", "glow", "fog", "car", "sign"]
    for n in range(evidence.ROUND_BUDGET):
        f = project.root / f"r{n}.txt"
        f.write_text(str(n), "utf-8")
        ah(capsys, project, "evidence", "add", str(f), "--kind", "result")
        code, res = ah(capsys, project, "review", "--by", "critic", "--worst", "major",
                       "--diff", f"1 {words[n]} {words[n + 1]} wrong - major")
        if n < evidence.ROUND_BUDGET - 1:
            assert res["status"] != "ask_user", res
    assert code == cli.EXIT_APPROVAL and res["status"] == "ask_user" and len(res["trend"]) == evidence.ROUND_BUDGET


def test_a_run_in_a_repository_without_commits_is_tied_to_the_code(tmp_path):
    root = tmp_path / "fresh"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "flag.py").write_text("x = 1\n", "utf-8")
    seen = runs.fingerprint(root)
    assert seen and seen["base_sha"] == runs.EMPTY_TREE
    assert runs.is_fresh({"fingerprint": seen}, root) is True
    (root / "flag.py").write_text("x = 2\n", "utf-8")
    assert runs.is_fresh({"fingerprint": seen}, root) is False


# --- lessons from friction, and what became of saved skills ---------------------------------

def test_the_hook_notes_what_the_user_writes_during_their_own_task(project, capsys, monkeypatch):
    from autoharness import lessons
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    said = {"hook_event_name": "UserPromptSubmit", "session_id": "owner-1", "prompt": "no, the title must be bold"}
    hook(capsys, monkeypatch, project, said)
    hook(capsys, monkeypatch, project, dict(said, session_id="other-2", prompt="something else entirely"))
    task = project.task()
    assert [m["text"] for m in lessons.user_messages(task)] == ["no, the title must be bold"]
    assert any("stepped in 1 time(s)" in line and "title must be bold" in line for line in lessons.friction(task))


def test_the_agent_cannot_accept_its_own_result_until_the_user_has_spoken(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")

    def call(command):
        return hook(capsys, monkeypatch, project, {"hook_event_name": "PreToolUse", "session_id": "owner-1",
                                                   "tool_name": "Bash", "tool_input": {"command": command}})

    accepted = 'autoharness teardown --accepted "small fix, tests pass" 2>&1 | tail -15'
    res = call(accepted)
    assert denied(res) and "user has said nothing" in res["hookSpecificOutput"]["permissionDecisionReason"]
    assert denied(call("autoharness teardown --force"))
    assert denied(call("autoharness teardown --accepted=fine"))
    assert not denied(call("autoharness teardown"))
    assert not denied(call('autoharness review --by self --diff "1 x" --worst none'))
    hook(capsys, monkeypatch, project, {"hook_event_name": "UserPromptSubmit", "session_id": "owner-1",
                                        "prompt": "fine, take it as it is"})
    assert not denied(call(accepted))


def test_a_background_task_notification_is_not_the_user_speaking(project, capsys, monkeypatch):
    from autoharness import lessons
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    # the agent harness delivers a finished background command as a prompt of its own: nobody typed it
    for text in ["<task-notification>\n<task-id>b7jgb6wjx</task-id>\n<status>completed</status>\n</task-notification>",
                 "  <system-reminder>\n[SYSTEM NOTIFICATION - NOT USER INPUT]\n</system-reminder>"]:
        hook(capsys, monkeypatch, project, {"hook_event_name": "UserPromptSubmit", "session_id": "owner-1",
                                            "prompt": text})
    task = project.task()
    assert lessons.user_messages(task) == []
    assert not any("stepped in" in line for line in lessons.friction(task))
    res = hook(capsys, monkeypatch, project, {"hook_event_name": "PreToolUse", "session_id": "owner-1",
                                              "tool_name": "Bash",
                                              "tool_input": {"command": 'autoharness teardown --accepted "ok"'}})
    assert denied(res)   # a notification cannot hand the agent the user's acceptance


# --- the project's own journal: a human entry for what each task did ------------------------

JOURNAL = ("# Журнал работ\n\nНовые записи — сверху.\n\n## 20.10.2026 — старая запись\n\nчто было\n\n"
           "## 18.10.2026 — ещё старее\n\nчто было раньше\n")
ENTRY = ("## 24.10.2026 — итоговая строка отчёта\n\nДобавлена строка итогов, заголовок исправлен; тесты отчёта "
         "прошли (`verify run`, B1). Замер: 42 строки в выгрузке.\n\n")


def test_teardown_asks_for_a_journal_entry_drafted_in_the_journals_own_style(project, capsys):
    import time as _time
    (project.root / "JOURNAL.md").write_text(JOURNAL, "utf-8")
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and res["status"] == "incomplete"
    assert any("JOURNAL.md" in p and "entry" in p for p in res["problems"])
    draft = Path(res["journal_draft"]).read_text("utf-8")
    assert draft.startswith("## " + _time.strftime("%d.%m.%Y"))       # the journal's date format, not ISO
    assert "totals row added" in draft and OK in draft and "passed" in draft
    assert "at the top" in " ".join(res["problems"])                    # newest first, as the journal is kept

    path = project.root / "JOURNAL.md"
    text = path.read_text("utf-8")
    path.write_text(text.replace("## 20.10.2026", "ок\n\n## 20.10.2026", 1), "utf-8")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and any("JOURNAL.md" in p for p in res["problems"])   # a word is not an entry
    path.write_text(text.replace("## 20.10.2026", ENTRY + "## 20.10.2026", 1), "utf-8")
    code, res = ah(capsys, project, "teardown")
    assert code == 0, res


def test_the_journal_command_shows_the_draft_and_where_it_goes(project, capsys):
    (project.root / "JOURNAL.md").write_text(JOURNAL, "utf-8")
    briefed(capsys, project)
    code, res = ah(capsys, project, "journal")
    assert code == 0 and res["journal"].endswith("JOURNAL.md") and res["order"] == "newest first"
    assert "totals row added" in res["draft"]


def test_no_journal_or_journal_off_asks_for_nothing_and_light_mode_only_warns(project, capsys):
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    code, res = ah(capsys, project, "teardown")
    assert code == 0 and not any("journal" in w.lower() for w in res.get("warnings", []))

    (project.root / "JOURNAL.md").write_text(JOURNAL, "utf-8")
    ah(capsys, project, "config", "set", "journal", "off")
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    code, res = ah(capsys, project, "teardown")
    assert code == 0, res

    ah(capsys, project, "config", "set", "journal", "JOURNAL.md")
    ah(capsys, project, "init", "commit the changes", "--mode", "light")
    code, res = ah(capsys, project, "teardown")
    assert code == 0 and any("JOURNAL.md" in w for w in res["warnings"])


def test_a_smooth_task_has_no_lessons_and_tears_down_at_once(project, capsys):
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    code, res = ah(capsys, project, "teardown")
    assert code == 0 and "lessons" not in res


def test_saved_skills_and_recipes_keep_a_record_of_what_became_of_them(project, capsys):
    from autoharness import lessons
    briefed(capsys, project)
    task = project.task()
    lessons.bump("skill", "poster-scenes", "offered")
    lessons.mark_used(task, "skill", "poster-scenes")
    lessons.mark_used(task, "skill", "poster-scenes")          # once per task
    assert task.info()["library_used"] == [["skill", "poster-scenes"]]
    lessons.settle(task, ["poster-scenes"], [])
    assert lessons.record("skill", "poster-scenes") == {"offered": 1, "used": 1, "kept": 1, "smooth": 1}
    for _ in range(2):
        lessons.bump("skill", "poster-scenes", "used", "removed", "friction")   # two later tasks dropped it
    assert "removed in most tasks" in lessons.record("skill", "poster-scenes")["note"]
    assert lessons.record("recipe", "never-used") == {}


# --- the task records: only autoharness writes them -------------------------------------

def test_teardown_refuses_a_task_record_changed_around_autoharness(project, capsys):
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    task = project.task()
    assert (task.dir / "task.sig").exists() and not task.tampered()
    record = task.dir / "task.json"
    info = json.loads(record.read_text("utf-8"))
    info["runs"][0]["command"] = "pytest -q"                 # an edit made with a write tool, not autoharness
    record.write_text(json.dumps(info, indent=2), "utf-8")
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and res["status"] == "tampered" and "changed outside autoharness" in res["problems"][0]
    assert "--force" in res["next"]
    assert ah(capsys, project, "teardown", "--force")[0] == 0


def test_an_evidence_copy_changed_after_it_was_recorded_shows(project, capsys, tmp_path):
    briefed(capsys, project)
    (tmp_path / "r.md").write_text("# Q3\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(tmp_path / "r.md"), "--kind", "result")
    task = project.task()
    Path(task.info()["evidence"][0]["file"]).write_text("# better\n", "utf-8")
    assert "evidence #1 changed" in task.tampered()[0]


def test_a_task_record_without_a_seal_or_key_is_not_judged(project, capsys, monkeypatch, tmp_path):
    briefed(capsys, project)
    task = project.task()
    (task.dir / "task.sig").unlink()                       # a task from before the seal
    assert task.tampered() == []
    task._update_info(note="x")
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "elsewhere"))   # another machine: no key here
    assert task.tampered() == []


@pytest.mark.parametrize("tool,tool_input,blocked", [
    ("Write", {"file_path": ".autoharness/tasks/x/task.json"}, True),
    ("Edit", {"file_path": "{root}/.autoharness/kept.json"}, True),
    ("Write", {"file_path": "{root}/.autoharness/config.json"}, False),   # the user's settings
    ("Write", {"file_path": "{root}/a.py"}, False),
    ("Write", {"TargetFile": "{root}/.autoharness/tasks/x/task.sig"}, True),   # agy names it TargetFile
    ("Bash", {"command": "echo '{}' > .autoharness/tasks/x/task.json"}, True),
    ("Bash", {"command": "sed -i 's/false/true/' .autoharness/tasks/x/task.json"}, True),
    ("Bash", {"command": "rm -rf .autoharness"}, True),
    ("PowerShell", {"command": r"Set-Content .autoharness\tasks\x\task.json '{}'"}, True),
    ("Bash", {"command": "python -c \"open('.autoharness/tasks/x/task.json','w').write('{}')\""}, True),
    ("Bash", {"command": "cat ~/.autoharness/integrity.key"}, True),
    ("Bash", {"command": "cat .autoharness/tasks/x/task.json 2>&1 | head"}, False),
    ("PowerShell", {"command": r"Get-Content .autoharness\tasks\x\task.json | ConvertFrom-Json"}, False),
    ("Bash", {"command": "python -c \"import json; print(open('.autoharness/x/task.json').read())\""}, False),
    ("Bash", {"command": "grep -r totals .autoharness > found.txt"}, False),
    ("Bash", {"command": "python -c \"import json; i=json.load(open('.autoharness/x/task.json')); "
                         "print(json.dumps(i))\""}, False),          # json.dumps only builds a string
    ("Bash", {"command": "python -c \"import json; json.dump({}, open('.autoharness/x/task.json','w'))\""},
     True),
    ("Bash", {"command": "echo '.autoharness/' >> .gitignore"}, False),
    ("Bash", {"command": "git commit -q -F - <<'EOF'\nfix: a copy changed in .autoharness/; rm it\nEOF\ngit log"},
     False),                                                        # a message about the records is no write
    ("Bash", {"command": 'git commit -m "x; rm .autoharness/tasks too"'}, False),
    ("Bash", {"command": "python - <<'EOF'\nimport pathlib\npathlib.Path('.autoharness/t/task.json')"
                         ".write_text('{}')\nEOF"}, True),         # a heredoc an interpreter runs is code
    ("Bash", {"command": "cd x && rm .autoharness/tasks/t/task.sig"}, True),
])
def test_the_hook_denies_writes_to_the_task_records(project, capsys, monkeypatch, tool, tool_input, blocked):
    briefed(capsys, project)
    tool_input = {k: v.replace("{root}", str(project.root)) for k, v in tool_input.items()}
    call = {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": tool, "tool_input": tool_input}
    res = hook(capsys, monkeypatch, project, call)
    assert bool(denied(res)) is blocked, (tool, tool_input, res)


# --- Stop: the agent's own open task sends it back once ----------------------------------

def test_stop_sends_the_owner_back_once_per_state_of_its_task(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    stop = {"hook_event_name": "Stop", "session_id": "owner-1", "stop_hook_active": False}
    res = hook(capsys, monkeypatch, project, stop)
    assert res["decision"] == "block" and "autoharness teardown" in res["reason"] and "verify run" in res["reason"]
    assert hook(capsys, monkeypatch, project, stop) is None              # nothing changed: the turn may end
    assert hook(capsys, monkeypatch, project, dict(stop, session_id="other-2")) is None   # not its task
    ah(capsys, project, "verify", "run", OK, "--for", "B1")
    assert hook(capsys, monkeypatch, project, dict(stop, stop_hook_active=True)) is None
    res = hook(capsys, monkeypatch, project, stop)                        # the task moved on: once more
    assert res["decision"] == "block" and "verify run" not in res["reason"]
    assert ah(capsys, project, "teardown")[0] == 0
    assert hook(capsys, monkeypatch, project, stop) is None              # torn down


def test_install_hook_adds_the_stop_event(tmp_path):
    settings = tmp_path / "settings.json"
    assert cli.install_hook(settings) == "installed"
    hooks = json.loads(settings.read_text("utf-8"))["hooks"]
    assert set(hooks) == {"UserPromptSubmit", "PreToolUse", "Stop"} and "matcher" not in hooks["Stop"][0]
    assert cli.install_hook(settings) == "already_installed"
    assert cli.install_hook(settings, remove=True) == "removed"
    assert not json.loads(settings.read_text("utf-8")).get("hooks")


# --- checks that cannot fail, and checks changed until they passed -----------------------

@pytest.mark.parametrize("command,trivial", [
    ("true", True), (":", True), ("exit 0", True), ("echo ok", True), ("Write-Output done", True),
    ('python -c "pass"', True), ('python -c "import sys; sys.exit(0)"', True), ("python3 -c \"print('ok')\"", True),
    ("cd tests && true", True), ("pytest -q", False), ("echo x | grep x", False), ("npm test", False),
    ('python -c "import app; app.check()"', False), ("python -c \"print(open('x').read())\"", False),
    ('python -c "pass" && pytest', False), ("exit 1", False),
])
def test_trivial_commands(command, trivial):
    assert runs.is_trivial(command) is trivial


def test_a_check_that_cannot_fail_does_not_count(project, capsys):
    briefed(capsys, project)
    code, res = ah(capsys, project, "verify", "run", "echo all good", "--for", "B1")
    assert code == 1 and res["status"] == "not_a_check" and "checks nothing" in res["next"]
    task = project.task()
    task._update_info(arbitrations=[{"n": 1, "verdict": "fix", "after_round": 0, "part": "totals", "check": "c"}])
    code, res = ah(capsys, project, "check", "--run", "true")
    assert code == 1 and "checks nothing" in res["error"]
    task._update_info(arbitrations=[])
    code, res = ah(capsys, project, "teardown")
    assert code == 0 and "B1" in res["checked"]["unchecked_items"]
    assert res["checked"]["brief_items"][0]["run"] == "run #1 not a check"
    assert any("checks nothing" in w for w in res["warnings"])


def test_a_check_changed_after_it_failed_is_flagged(project, capsys):
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", FAIL, "--for", "B1")
    other = f'{PY} -c "import json; print(1)"'
    code, res = ah(capsys, project, "verify", "run", other, "--for", "B1")
    assert code == 0 and "changed after it failed" in res["run"]["check_changed"]
    assert "tell the user why the check changed" in res["next"]
    ah(capsys, project, "verify", "run", FAIL, "--for", "B2")
    ah(capsys, project, "verify", "run", FAIL.replace("sys.exit(3)", "sys.exit(0)"), "--for", "B2")
    code, res = ah(capsys, project, "teardown")
    if res["status"] == "lessons":
        code, res = ah(capsys, project, "teardown")
    flagged = [r for r in res["checked"]["ran"] if r.get("check_changed")]
    assert [r["n"] for r in flagged] == [2, 4]
    assert sum("changed after it failed" in w for w in res["warnings"]) == 2


# --- the same call over and over is a loop -----------------------------------------------

def test_the_hook_stops_the_same_call_made_over_and_over(project, capsys, monkeypatch):
    briefed(capsys, project)
    call = {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Bash",
            "tool_input": {"command": "curl -s http://localhost:8000/health"}}
    for _ in range(cli.REPEAT_LIMIT):
        assert hook(capsys, monkeypatch, project, call) is None
    res = hook(capsys, monkeypatch, project, call)
    assert denied(res) and "same Bash call" in res["hookSpecificOutput"]["permissionDecisionReason"]
    other = dict(call, tool_input={"command": "cat server.log"})
    assert hook(capsys, monkeypatch, project, other) is None           # something else breaks the streak
    assert hook(capsys, monkeypatch, project, call) is None
    assert hook(capsys, monkeypatch, project, dict(call, session_id="s2")) is None   # per session


# --- rulings: settled points travel to later tasks of the project ------------------------

def test_settled_points_and_the_users_rulings_reach_later_critics(project, capsys, tmp_path):
    critic_ready(capsys, project, tmp_path)
    code, res = ah(capsys, project, "critic")
    f = tmp_path / "a.txt"
    f.write_text(f"ANSWER-ID: {res['answer_id']}\n1. title spacing (minor)\nVERDICT: minor\n", "utf-8")
    code, res = ah(capsys, project, "review", "--answer-file", str(f),
                   "--settled", "the header font matches the reference: measured 14px in both")
    assert code == 0
    code, res = ah(capsys, project, "ruling", "add", "totals should be bold", "--reason", "the user: keep them plain")
    assert code == 0 and res["ruling"]["by"] == "user"
    code, res = ah(capsys, project, "ruling", "list")
    assert [r["by"] for r in res["rulings"]] == ["critic", "user"]
    assert "!rulings.json" in (project.state / ".gitignore").read_text("utf-8")
    ah(capsys, project, "teardown", "--force")
    ah(capsys, project, "init", "fix the yearly report too")
    ah(capsys, project, *BRIEF, "--review", "critic")
    (tmp_path / "r2.md").write_text("# Y\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(tmp_path / "r2.md"), "--kind", "result")
    code, res = ah(capsys, project, "critic")
    assert "header font matches the reference" in res["prompt"] and "a critic settled it" in res["prompt"]
    assert "totals should be bold (the user rejected this point: the user: keep them plain)" in res["prompt"]
    code, res = ah(capsys, project, "ruling", "add", "totals must be bold", "--reason", "fine, bold")
    assert res["ruling"]["replaces"] == [2]                           # the same point ruled again
    code, res = ah(capsys, project, "ruling", "remove", "3")
    assert code == 0 and ah(capsys, project, "ruling", "list")[1]["rulings"][0]["by"] == "critic"


# --- what reviewers are told: claimed checks, and the reliability list for code -----------

RELIABILITY = [f"- R{i} " for i in range(1, 9)]


def test_a_code_diff_brings_the_reliability_checklist_to_every_review(project, capsys):
    briefed(capsys, project, "--review", "pair")
    (project.root / "store.py").write_text("open('state.json', 'w').write('{}')\n", "utf-8")
    code, res = ah(capsys, project, "evidence", "diff")
    hint = res["next"]
    assert code == 0 and all(r in hint for r in RELIABILITY) and "minimal mechanism" in hint
    assert "did not run is said as not run" in hint
    code, res = ah(capsys, project, "critic")
    for prompt in (res["prompt"], res["quality"]["prompt"]):
        assert all(r in prompt for r in RELIABILITY) and "hardening on top of the contract" in prompt
        assert "presented as checked when it was not" in prompt


def test_a_diff_without_code_gets_no_reliability_checklist(project, capsys, tmp_path):
    briefed(capsys, project, "--review", "pair")
    (project.root / "README.md").write_text("# Notes\n", "utf-8")
    (project.root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    code, res = ah(capsys, project, "evidence", "diff")
    assert code == 0 and "- R1 " not in res["next"] and "did not run is said as not run" in res["next"]
    code, res = ah(capsys, project, "critic")
    for prompt in (res["prompt"], res["quality"]["prompt"]):
        assert not any(r in prompt for r in RELIABILITY)
        assert "presented as checked when it was not" in prompt   # claims are judged in any task
    # an image result after an earlier code diff is not code either: the list follows the latest whole result
    (project.root / "store.py").write_text("x = 1\n", "utf-8")
    ah(capsys, project, "evidence", "diff")
    shot = tmp_path / "shot.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    code, res = ah(capsys, project, "evidence", "add", str(shot), "--kind", "result")
    assert code == 0 and "- R1 " not in res["next"]


@pytest.mark.parametrize("name", ["ф.py", "Makefile", "app.vue"], ids=["quoted-path", "no-suffix", "vue"])
def test_code_is_found_in_quoted_and_suffixless_paths(project, capsys, name):
    git = lambda *a: subprocess.run(["git", *a], cwd=project.root, check=True, capture_output=True)  # noqa: E731
    git("config", "core.quotePath", "true")   # git's default: "a/\321\204.py" in the diff header
    (project.root / name).write_text("x = 1\n", "utf-8")
    git("add", name)
    git("commit", "-qm", "add")
    briefed(capsys, project)
    (project.root / name).write_text("x = 2\n", "utf-8")
    code, res = ah(capsys, project, "evidence", "diff")
    assert code == 0 and "- R1 " in res["next"]


def test_a_lost_diff_file_keeps_the_checklist(project, capsys):
    briefed(capsys, project)
    (project.root / "README.md").write_text("# Notes\n", "utf-8")
    ah(capsys, project, "evidence", "diff")
    task = project.task()
    Path(evidence.latest(task, "result")["file"]).unlink()
    # unknown is neither "code" nor "no code": the reviewer is told so, and no checklist is added to a text task
    assert evidence.code_changed(task) is None
    hint = evidence.self_review_hint(task)
    assert "could not be read" in hint and "- R1 " not in hint


def test_code_is_read_from_file_headers_not_hunks():
    patch = (b"diff --git a/notes.md b/notes.md\n--- a/notes.md\n+++ b/notes.md\n@@ -1,2 +1 @@\n"
             b"--- a/x.py\n+++ b/y.py\n")      # a Markdown doc quoting a diff: its lines are content
    assert evidence.diff_paths(patch) == ["notes.md", "notes.md", "notes.md"]


def test_a_code_task_matched_to_an_image_still_gets_the_checklist(project, capsys, tmp_path):
    briefed(capsys, project)
    shot = tmp_path / "screen.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n")
    ah(capsys, project, "evidence", "add", str(shot), "--kind", "reference")
    (project.root / "page.tsx").write_text("export const P = () => null\n", "utf-8")
    code, res = ah(capsys, project, "evidence", "diff")
    assert "did not run is said as not run" in res["next"] and "- R1 " in res["next"]   # the first result too
    code, res = ah(capsys, project, "critic")
    assert code == 0 and "- R1 " in res["prompt"]


def test_a_code_file_added_as_the_result_gets_the_checklist(project, capsys, tmp_path):
    briefed(capsys, project)
    (tmp_path / "draft.md").write_text("# a\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(tmp_path / "draft.md"), "--kind", "result")
    script = tmp_path / "tool.py"
    script.write_text("print(1)\n", "utf-8")
    code, res = ah(capsys, project, "evidence", "add", str(script), "--kind", "result")
    assert code == 0 and "- R1 " in res["next"]


def test_a_rename_from_code_counts_as_code(project, capsys):
    git = lambda *a: subprocess.run(["git", *a], cwd=project.root, check=True, capture_output=True)  # noqa: E731
    briefed(capsys, project)
    git("mv", "a.py", "a.md")
    code, res = ah(capsys, project, "evidence", "diff")
    assert code == 0 and "- R1 " in res["next"]


def test_a_self_review_of_code_that_names_no_check_is_warned(project, capsys):
    briefed(capsys, project)
    (project.root / "a.py").write_text("x = 2\n", "utf-8")
    ah(capsys, project, "evidence", "diff")
    code, res = ah(capsys, project, "review", "--by", "self", "--diff", "1 looks fine", "--worst", "none")
    assert code == 0 and any("names no item of the reliability list" in w for w in res["review"]["warnings"])
    code, res = ah(capsys, project, "review", "--by", "self", "--diff", "1 R1 n/a: no file writes", "--worst", "none")
    assert not any("reliability list" in w for w in res["review"].get("warnings", []))


@pytest.mark.parametrize("skill, warned", [
    ("Read the state, then write the file back.\n", True),
    ("Save the config to config.json when done.\n", True),
    ("Сначала читай, потом пиши файл.\n", True),
    ("Write the file atomically: a temp file, then os.replace.\n", False),
    ("Всегда пиши атомарно.\n", False),
    ("Сохрани состояние через временный файл.\n", False),
    ("Write a short summary for the user.\n", False),
    ("Write a script file, then run it.\n", False),        # a file the agent produces, not state
    ("Open the page and save the HTML file.\n", False),
    ("Persist the session state between runs.\n", True),
    # round-1 critic: the ordinary ways a skill says it, and words that only sound like an atomic write
    ("Update the state file after each step.\n", True),
    ("Store the results in results.json for the next run.\n", True),
    ("Save the settings to settings.yaml.\n", True),
    ("Append each finding to findings.jsonl.\n", True),
    ("Write the index to index.toml so the next run reads it.\n", True),
    ("Keep the session state in session.db between runs.\n", True),
    ("Save progress to notes.md and read it next session.\n", True),
    ("Сохраняй прогресс в progress.yaml\n", True),
    ("Save the state file. Use atomic commits.\n", True),
    ("Save state.json. Rename the variable if needed.\n", True),
    ("Record the results in the report.\n", False),         # prose, no file another run reads
    ("Keep the session alive rather than relying on the URL between sessions.\n", False),
    # round-2 critic: file names as SKILL.md writes them, saved state with no file word, negations
    ("Write the current step to `state.json`.\n", True),
    ("Write `state.json` with the current step.\n", True),
    ("Write the result to .autoharness/state.json\n", True),
    ("Update .claude/memory/notes.json after each step.\n", True),
    ("Save the state to disk after each step.\n", True),
    ("Save the task state after each step.\n", True),
    ("Сохрани состояние задачи в конце.\n", True),
    ("Записывай состояние задачи в файл.\n", True),
    ("Save state.json. Delete the temp file afterwards.\n", True),
    ("Do not write to settings.json.\n", False),
    ("Keep config.yaml unchanged.\n", False),
    ("Write the report to report.csv for the user.\n", False),
    ("Run npm install; it updates package-lock.json.\n", False),
    ("Use persistent state in the game loop.\n", False),
    # round-3 critic: any verb that changes the file, and a temp file that is not the write's
    ("Overwrite state.json with the new step.\n", True),
    ("Edit state.json to mark the step done.\n", True),
    ("Add an entry to log.jsonl for each run.\n", True),
    ("Log each finding to findings.jsonl.\n", True),
    ("Put the token in auth.json.\n", True),
    ("Rewrite the cache file after each run.\n", True),
    ("Write the state to state.json. Use a temp file for the download.\n", True),
    ("1. Set `\"done\": true` in `.task/plan.json`.\n", True),
    ("Внеси запись в journal.jsonl после шага.\n", True),
    ("Write the state to a temp file, then rename it over state.json.\n", False),
    ("Read config.yaml to find the port.\n", False),
    ("Never edit lock.json by hand.\n", False),
    ("The CLI stores its token in auth.json.\n", False),
    ("Set `jsxImportSource` in `tsconfig.json`.\n", False),   # a project manifest, edited by hand
    ("---\nname: x\ndescription: Create and edit state.json files\n---\n# x\n", False),  # frontmatter
    # round-4 critic: a lead-in before the verb, a way of writing said of something else, a test as the object
    ("You must write progress to progress.json after each step.\n", True),
    ("Please save the queue to queue.json.\n", True),
    ("Remember to update todo.json.\n", True),
    ("Use json.dump to write the state.\n", True),
    ("Не забудь записать результат в result.json.\n", True),
    ("Write state.json. Commit atomically.\n", True),
    ("Write state.json. Then use os.replace to rename the backup.\n", True),
    ("State files are written atomically.\n\nUpdate queue.json after each task.\n", False),
    ("Write a test that checks settings.json is parsed.\n", False),
    ("Add tests for config.yaml parsing.\n", False),
    ("Cache files are verified at write time.\n", False),
    ("## queue.json update\n", False),
    ("npx shadcn add https://example.com/r/item.json\n", False),
    # round-5 critic: a negation in another clause, an atomic write of something else, code as the object
    ("If the user does not answer, save the state to state.json.\n", True),
    ("If state.json does not exist yet, create it and write the first step.\n", True),
    ("Never skip a step: after each one, write progress to progress.json.\n", True),
    ("Если ответа нет, сохрани состояние в state.json.\n", True),
    ("Write the report atomically.\n\nUpdate queue.json after each task.\n", True),
    ("Serialize the plan to plan.json at the end of the step.\n", True),
    ("You should never modify history.jsonl.\n", False),
    ("If the file is missing, don't create state.json.\n", False),
    ("Write a Python script that parses data.json.\n", False),
    ("All state files are written atomically.\n\nUpdate queue.json after each task.\n", False),
    # round-6 critic: a verb at the start of a file name is part of the name
    ("Read log.jsonl to find the last error.\n", False),
    ("Parse record.csv and show totals.\n", False),
    # round-6 critic minors: temp file negation, atomic paragraph scope, atomic phrasings, semicolon split, maintain
    ("Write the state to state.json without a temp file.\n", True),
    ("Write state.json directly, no temp file needed.\n", True),
    ("Write the summary atomically to summary.md. Update queue.json after each task.\n", True),
    ("Write state.json, it must be atomic.\n", False),
    ("Write state.json in one atomic step.\n", False),
    ("The skill keeps its memory in memory.json; update it after every answer.\n", True),
    ("Maintain a progress.json file with the steps done.\n", True),
], ids=["write-back", "save-config", "ru-write", "atomic", "ru-atomic", "ru-temp", "no-file", "script", "html",
        "state", "state-file", "results-json", "yaml", "jsonl", "toml", "db", "next-session", "ru-yaml",
        "atomic-commits", "rename-variable", "record-results", "keep-alive", "backticks", "backticks-first",
        "dir-path", "dot-dir", "to-disk", "task-state", "ru-state", "ru-state-file", "temp-delete", "negated",
        "unchanged", "for-user", "tool-writes", "persistent", "overwrite", "edit", "add-entry", "log", "put",
        "rewrite", "temp-download", "set-list-item", "ru-entry", "temp-rename", "read-only", "never-edit",
        "third-person", "manifest", "frontmatter", "must", "please", "remember", "json-dump", "ru-dont-forget",
        "commit-atomically", "replace-backup", "atomic-elsewhere", "test-object", "tests-for", "noun-use",
        "heading", "url", "if-not", "if-missing", "never-skip", "ru-if-no", "atomic-other", "serialize",
        "never-modify", "dont-create", "script-object", "blanket-atomic", "log-file-name", "record-file-name",
        "no-temp-without", "no-temp-needed", "atomic-summary-scope", "must-be-atomic", "in-one-atomic-step",
        "semicolon-split", "maintain-verb"])
def test_craft_asks_a_skill_that_writes_files_to_say_how(skill, warned):
    found = [w for w in library.craft("Use when the user asks for a report", skill) if "(R1)" in w]
    assert bool(found) is warned


@pytest.mark.parametrize("line", ["a" * 40000, "a." * 20000, "x/" * 20000 + ".json"], ids=["word", "dots", "path"])
def test_craft_reads_a_long_hostile_line_in_linear_time(line):
    start = time.monotonic()
    library.writes_saved_state("Write " + line + "\n")
    assert time.monotonic() - start < 2       # was 84 s for "a." * 20000 before the name was bounded (R7)


# --- a pair of reviewers: what was asked, and how it is done ------------------------------

def pair_round(capsys, project, tmp_path, critic_text, quality_text):
    code, res = ah(capsys, project, "critic")
    assert code == 0 and "quality" in res and "--quality-file" in res["next"]
    a, q = tmp_path / "a.txt", tmp_path / "q.txt"
    a.write_text(f"ANSWER-ID: {res['answer_id']}\n{critic_text}", "utf-8")
    q.write_text(f"ANSWER-ID: {res['quality']['answer_id']}\n{quality_text}", "utf-8")
    return res, a, q


def test_a_pair_review_needs_both_answers_and_takes_the_worse_verdict(project, capsys, tmp_path):
    briefed(capsys, project, "--review", "pair")
    (project.root / "a.py").write_text("x = 2\n", "utf-8")
    ah(capsys, project, "evidence", "diff")
    res, a, q = pair_round(capsys, project, tmp_path, "No differences.\nVERDICT: none\n",
                           "1. a.py:1 crashes on empty input (major, fixable)\nVERDICT: major\n")
    assert "code reviewer" in res["quality"]["prompt"] and "Not your job" in res["quality"]["prompt"]
    code, err = ah(capsys, project, "review", "--answer-file", str(a))
    assert code == 1 and "--quality-file" in err["error"]
    code, err = ah(capsys, project, "review", "--answer-file", str(q))
    assert code == 1                                                  # the quality answer is not a critic's
    code, res = ah(capsys, project, "review", "--answer-file", str(a), "--quality-file", str(q))
    review = res["review"]
    assert code == 0 and review["worst"] == "major" and review["quality"]["verdict"] == "major"
    assert review["diff"] == "1. [code quality] a.py:1 crashes on empty input (major, fixable)"
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and any("major" in p for p in res["problems"])
    # after the fix both run again; the next quality prompt sees the previous quality review
    (project.root / "a.py").write_text("x = 3\n", "utf-8")
    ah(capsys, project, "evidence", "diff")
    res, a, q = pair_round(capsys, project, tmp_path, "No differences.\nVERDICT: none\n",
                           "No differences.\nVERDICT: none\n")
    assert "crashes on empty input" in res["quality"]["prompt"]
    code, res = ah(capsys, project, "review", "--answer-file", str(a), "--quality-file", str(q))
    assert code == 0 and res["review"]["worst"] == "none"
    code, res = ah(capsys, project, "teardown")
    if res["status"] == "lessons":
        code, res = ah(capsys, project, "teardown")
    assert code == 0, res


def test_a_single_critic_round_does_not_satisfy_a_pair_brief(project, capsys, tmp_path):
    briefed(capsys, project, "--review", "pair")
    (tmp_path / "r.md").write_text("# Q3\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(tmp_path / "r.md"), "--kind", "result")
    ah(capsys, project, "critic")
    ah(capsys, project, "review", "--by", "critic", "--diff", "none", "--worst", "none")   # retold, no pair
    code, res = ah(capsys, project, "teardown")
    assert code == 1 and any("no code-quality reviewer" in p for p in res["problems"])


def test_critic_run_runs_both_reviewers_of_a_pair(project, capsys, tmp_path, monkeypatch):
    briefed(capsys, project, "--review", "pair")
    (tmp_path / "r.md").write_text("# Q3\n", "utf-8")
    ah(capsys, project, "evidence", "add", str(tmp_path / "r.md"), "--kind", "result")
    started = []

    def fake(agent, root, prompt_file, answer_file, timeout, answer_id):
        started.append(Path(prompt_file).name)
        verdict = "1. leaks a file handle (minor)\nVERDICT: minor" if "quality" in Path(prompt_file).name else \
            "No differences.\nVERDICT: none"
        answer_file.write_text(f"ANSWER-ID: {answer_id}\n{verdict}\n", "utf-8")
        return answer_file.read_text("utf-8")

    monkeypatch.setattr(reviewers, "run", fake)
    code, res = ah(capsys, project, "critic", "--run", "claude")
    assert code == 0 and sorted(started) == ["critic-01.txt", "quality-01.txt"]
    assert res["review"]["worst"] == "minor" and "leaks a file handle" in res["review"]["diff"]


# --- insights: small conclusions whose confidence grows -----------------------------------

def test_an_insight_reached_again_is_merged_and_shown_to_related_tasks(project, capsys):
    from autoharness import lessons
    briefed(capsys, project)
    code, res = ah(capsys, project, "lesson", "add", "When the quarterly report totals look wrong, check the "
                                                   "currency rounding in the export first")
    assert code == 0 and not res["merged"] and res["insight"]["confirmed"] == 1
    code, res = ah(capsys, project, "lesson", "add", "check the export currency rounding first when report totals "
                                                   "are wrong")
    assert res["merged"] and res["insight"]["confirmed"] == 1         # one task confirms it once
    for n in (2, 3):
        assert ah(capsys, project, "teardown", "--force")[0] == 0
        code, res = ah(capsys, project, "init", f"the quarterly report totals are wrong again, take {n}")
        assert res["insights"][0]["confirmed"] == n - 1 and "insights" in res["next"]
        ah(capsys, project, *BRIEF)
        code, res = ah(capsys, project, "lesson", "add", "report totals wrong: check currency rounding in the export")
        assert res["merged"] and res["insight"]["confirmed"] == n
    assert "lesson fold" in res["next"] and lessons.ripe()[0]["confirmed"] == 3
    code, res = ah(capsys, project, "lesson", "add", "a different conclusion about vector gradients and filters")
    assert not res["merged"]
    code, res = ah(capsys, project, "lesson", "fold", "1", "--skill", "report-totals")
    assert res["insight"]["skill"] == "report-totals" and lessons.ripe() == []
    code, res = ah(capsys, project, "init", "the quarterly report totals are wrong again")
    assert "insights" not in res or all(i["id"] != 1 for i in res["insights"])


def test_the_user_ending_the_task_is_not_held_up_for_lessons(project, capsys):
    briefed(capsys, project)
    ah(capsys, project, "verify", "run", FAIL, "--for", "B1")
    ah(capsys, project, "verify", "run", OK, "--for", "B1")       # friction: failed, then passed
    code, res = ah(capsys, project, "teardown", "--accepted", "stop, that is enough")
    assert code == 0 and res["status"] == "ok" and res["lessons"]
    assert "offer once" in res["next"]


def test_min_mode_raises_a_lighter_choice(project, capsys, monkeypatch):
    monkeypatch.setenv("AUTOHARNESS_MIN_MODE", "full")
    code, res = ah(capsys, project, "init", "fix the quarterly report", "--mode", "light")
    assert code == 0 and res["mode"] == "full" and "min_mode" in res["mode_raised"]
    assert project.task().info()["mode"] == "full"
    ah(capsys, project, "teardown", "--force")
    monkeypatch.setenv("AUTOHARNESS_MIN_MODE", "any")
    code, res = ah(capsys, project, "init", "fix the yearly report", "--mode", "light")
    assert res["mode"] == "light" and "mode_raised" not in res


def test_an_agent_started_from_another_agents_shell_is_its_own_session(project, capsys, monkeypatch):
    from autoharness import agents
    env = {"CLAUDE_CODE_SESSION_ID": "outer", "ANTIGRAVITY_CONVERSATION_ID": "inner"}
    assert agents.session_id(env, agent="agy") == "inner" and agents.session_id(env, agent="claude") == "outer"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "inner")
    code = cli.main(["--agent", "agy", "--project", str(project.root), "init", "fix the quarterly report"])
    capsys.readouterr()
    assert code == 0 and Project(project.root, "agy").task().info()["owner"] == "inner"


def test_a_command_without_agent_keeps_the_tasks_agent_session(project, capsys, monkeypatch):
    from autoharness import agents
    env = {"CLAUDE_CODE_SESSION_ID": "outer", "ANTIGRAVITY_CONVERSATION_ID": "inner", "ANTIGRAVITY_AGENT": "1",
           "CLAUDECODE": "1"}
    assert agents.session_id(env) == "inner"   # the agent detected, not the first id found
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "outer")
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "inner")
    assert cli.main(["--agent", "agy", "--project", str(project.root), "init", "fix the quarterly report"]) == 0
    capsys.readouterr()
    code, res = ah(capsys, project, *BRIEF)   # no --agent: still the task's agy session, not refused
    assert code == 0, res


# --- the user's latest message sets the next task, and the agent's own skills count -----------------------

def say(capsys, monkeypatch, project, text, sid="owner-1"):
    return hook(capsys, monkeypatch, project, {"hook_event_name": "UserPromptSubmit", "session_id": sid,
                                               "prompt": text})


@pytest.mark.parametrize("end", ["teardown", "waive"])
def test_init_reads_the_latest_message_not_the_one_an_earlier_task_started_with(project, capsys, monkeypatch, end):
    say(capsys, monkeypatch, project, "debug the failing tests of the quarterly report")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    if end == "waive":
        ah(capsys, project, "waive", "owner-1", "--reason", "skip it")
    say(capsys, monkeypatch, project, "fine, take it as it is")   # the hook sees the briefed task: state done
    ah(capsys, project, "teardown", "--accepted", "fine, take it as it is")
    say(capsys, monkeypatch, project, "fix the typo in the readme")
    code, res = ah(capsys, project, "init", "fix the typo in the readme", "--mode", "light")
    assert code == 0 and res["mode"] == "light" and "mode_raised" not in res, res
    assert project.task().info().get("prompt") == "fix the typo in the readme"


def test_a_message_during_a_task_does_not_become_its_starting_prompt(project, capsys, monkeypatch):
    say(capsys, monkeypatch, project, "fix the quarterly report")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    briefed(capsys, project)
    say(capsys, monkeypatch, project, "also open it in a browser")
    assert cli.session_state("owner-1")["prompt"] == "fix the quarterly report"


def test_the_raise_to_full_names_the_words_and_where_they_came_from(project, capsys, monkeypatch):
    say(capsys, monkeypatch, project, "look at the pull request on github")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-1")
    code, res = ah(capsys, project, "init", "check the form in a browser", "--mode", "light")
    raised = res["mode_raised"]
    assert code == 0 and res["mode"] == "full", res
    assert re.search(r'"browser"[^()]* in the task text', raised), raised
    assert re.search(r'"github"[^()]* in the user\'s message', raised), raised
    assert not re.search(r'"github"[^()]* in the task text', raised), raised


def test_a_skill_the_agent_already_has_covers_an_area(project):
    user_skill = Path.home() / ".claude" / "skills" / "my-commits" / "SKILL.md"
    user_skill.parent.mkdir(parents=True)
    user_skill.write_text("---\nname: my-commits\ndescription: commits\n---\n", "utf-8")
    plugin_skill = Path.home() / ".claude" / "plugins" / "cache" / "x" / "skills" / "deep-debug" / "SKILL.md"
    plugin_skill.parent.mkdir(parents=True)
    plugin_skill.write_text("---\nname: deep-debug\ndescription: debug\n---\n", "utf-8")
    searches = [{"query": "git", "results": []}, {"query": "debug", "results": []}]
    text = "commits: skill my-commits (searched: git); debugging: skill deep-debug (searched: debug)"
    candidates = "my-commits: take, mine; deep-debug: take, a plugin's"
    with pytest.raises(cli.HarnessError, match="my-commits"):
        cli._check_domains(text, [], candidates, searches, (), ())
    assert cli._check_domains(text, [], candidates, searches, (), (), ["my-commits", "deep-debug"]) == text


def test_brief_takes_the_users_own_skill_as_an_areas_cover(project, capsys):
    user_skill = Path.home() / ".claude" / "skills" / "my-commits" / "SKILL.md"
    user_skill.parent.mkdir(parents=True)
    user_skill.write_text("---\nname: my-commits\ndescription: commits\n---\n", "utf-8")
    ah(capsys, project, "init", "fix the quarterly report")
    project.task()._update_info(searches=[{"kind": "skill", "query": "git", "results": []}])
    argv = list(BRIEF)
    argv[argv.index("--domains") + 1] = ("commits: skill my-commits (searched: git); "
                                         "layout: create test-layout (searched: git)")
    argv[argv.index("--candidates") + 1] = "my-commits: take, the user's own"
    argv[argv.index("--gaps") + 1] = "create test-layout: layout"
    code, res = ah(capsys, project, *argv)
    assert code == 0, res


# --- items that say nothing to act on: warnings, never refusals ---------------------------------------

def brief_creating(capsys, project, domains, gaps):
    ah(capsys, project, "init", "fix the quarterly report")
    project.task()._update_info(searches=[{"kind": "skill", "query": q, "results": []}
                                          for q in ("payments", "webhooks")])
    argv = list(BRIEF)
    argv[argv.index("--domains") + 1] = domains
    argv[argv.index("--gaps") + 1] = gaps
    return ah(capsys, project, *argv)


def test_a_create_that_only_restates_its_area_is_warned_about_not_refused(project, capsys):
    code, res = brief_creating(capsys, project,
                               "payments API: create payments-helper (searched: payments); "
                               "webhooks: create payment-webhook-signature (searched: webhooks)",
                               "create payments-helper: payments; create payment-webhook-signature: signatures")
    assert code == 0, res
    hollow = [w for w in res["warnings"] if "names nothing beyond" in w]
    assert len(hollow) == 1 and "payments-helper" in hollow[0], res["warnings"]


@pytest.mark.parametrize("text, loose", [
    ("Когда правишь парсер, делай аккуратно, потому что легко сломать", True),
    ("When writing hooks, follow best practices, because they run on every message", True),
    ("Когда пишешь state.json, писать правильно: через временный файл и os.replace, потому что иначе он пустеет",
     False),
    ("When a test is flaky, run it with `pytest -x` before blaming the code", False),
])
def test_a_vague_lesson_is_recorded_with_a_warning(project, capsys, text, loose):
    code, res = ah(capsys, project, "lesson", "add", text)
    assert code == 0 and res["insight"]["text"]
    assert bool(res.get("warnings")) == loose, res


def test_craft_warns_on_a_step_that_names_nothing_concrete():
    head = "---\nname: x\ndescription: use when the report totals are wrong\n---\n## Steps\n\n"
    assert any("vague words" in w for w in library.craft("use when the report totals are wrong",
                                                          head + "- Write clean code and test it properly.\n"))
    assert not any("vague words" in w for w in library.craft("use when the report totals are wrong",
                                                              head + "- Run `pytest -q` and read every failure.\n"
                                                              "- Write it properly: a temp file, then os.replace.\n"))


@pytest.mark.parametrize("step, loose", [
    ("1. Check the result carefully against\n   `ref.png` at 100% zoom.", False),   # a wrapped item, read whole
    ("- Be careful not to delete the user's drafts.", False),   # says what to do besides the vague word
    ("- Read the reference image carefully before drawing the first line.", False),
    ("1. Test it\n   properly.", True),
    ("- Делай всё аккуратно и правильно.", True),
])
def test_a_skill_step_warns_only_when_it_is_nothing_but_vague_words(step, loose):
    from autoharness import vague
    assert bool(vague.vague_steps(f"## Steps\n\n{step}\n\n## How to verify\n\n- Write it properly.\n")) == loose


@pytest.mark.parametrize("text", ["Do it carefully, i.e. properly.", "Делай аккуратно, т.е. правильно.",
                                  "Write clean code and/or test properly."])
def test_abbreviations_are_not_concrete(text):
    from autoharness import vague
    assert vague.vague(text)


def test_a_short_name_part_said_by_the_query_is_hollow():
    from autoharness import vague
    assert vague.hollow_create("logs", "log", "logging")
    for name, query in (("sqlite", "sql"), ("webhook", "web"), ("gitignore", "git")):
        assert not vague.hollow_create("storage", name, query), name   # a short word does not cover a longer part


def test_cursor_session_id_is_detected():
    from autoharness import agents
    assert agents.session_id({"CURSOR_CONVERSATION_ID": "c1"}, agent="cursor") == "c1"
    assert agents.session_id({"CURSOR_CONVERSATION_ID": "c1"}, agent="agent") == "c1"
    assert agents.session_id({"CURSOR_SESSION_ID": "s1"}, agent="cursor") == "s1"


def test_coverage_line_reads_e_items(tmp_path, project):
    from autoharness import answers
    task = project.init_task("test")
    nonce = answers.issue(task, "critic", "result #1")
    f = tmp_path / "answer.txt"
    f.write_text(f"ANSWER-ID: {nonce}\n\n## Brief coverage\nB1: met\nP1: met\nE1: met\n\nVERDICT: none\n", "utf-8")
    parsed = answers.read(project.task(), f, "critic", "result #1")
    assert parsed["coverage"] == {"B1": "met", "P1": "met", "E1": "met"}


def test_accept_line_is_not_included_in_unrequested(tmp_path, project):
    from autoharness import answers
    task = project.init_task("test")
    nonce = answers.issue(task, "critic", "result #1")
    f = tmp_path / "answer.txt"
    f.write_text(f"ANSWER-ID: {nonce}\n\n## Unrequested\n- extra button\n\nACCEPT: no - broken\nVERDICT: major\n", "utf-8")
    parsed = answers.read(project.task(), f, "critic", "result #1")
    assert parsed["unrequested"] == "- extra button"
    assert parsed["accept"]["accept"] == "no"
    assert "broken" in parsed["accept"]["why"]


def test_numbered_splits_inline_numbered_items_without_punctuation():
    from autoharness import runs
    brief = {"goal": "1 first thing 2 second thing 3 third thing"}
    items = runs.brief_items(brief)
    assert len(items) == 3
    assert items[0]["id"] == "B1" and items[0]["text"] == "first thing"
    assert items[1]["id"] == "B2" and items[1]["text"] == "second thing"
    assert items[2]["id"] == "B3" and items[2]["text"] == "third thing"


def test_vague_items_ignores_fenced_code_blocks():
    from autoharness import vague
    md = """## Steps

- First step that is fine.
```bash
- do it properly
- make it clean
```
- Second step that is fine.
"""
    items = vague.items(md)
    assert items == ["First step that is fine.", "Second step that is fine."]
    assert not vague.vague_steps(md)


def test_check_domains_accepts_have_mcp_servers():
    searches = [{"query": "git", "results": []}, {"query": "browser", "results": []}]
    text = "version_control: mcp github (searched: git); browser: mcp playwright (searched: browser)"
    candidates = "github: take, github server; playwright: take, browser control"
    with pytest.raises(cli.HarnessError, match="github"):
        cli._check_domains(text, [], candidates, searches, builtin=(), kept=(), have=(), have_mcp=())
    assert cli._check_domains(text, [], candidates, searches, builtin=(), kept=(), have=(), have_mcp=["github", "playwright"]) == text


def test_hook_pending_allows_writing_args_files(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    prompt = {"hook_event_name": "UserPromptSubmit", "session_id": "s1", "prompt": "please fix the quarterly report"}
    hook(capsys, monkeypatch, project, prompt)
    # state is now pending
    # Writing normal source file is denied
    write_code = {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Write",
                  "tool_input": {"file_path": "src/fix.py", "content": "x = 1"}}
    res = hook(capsys, monkeypatch, project, write_code)
    assert denied(res) and "autoharness first" in res["hookSpecificOutput"]["permissionDecisionReason"]

    # Writing args.json or brief.json or payload.json or .autoharness/args.json is allowed
    for args_name in ("args.json", "brief.json", "payload.json", "task.args.json", ".autoharness/args.json"):
        write_args = {"hook_event_name": "PreToolUse", "session_id": "s1", "tool_name": "Write",
                      "tool_input": {"file_path": args_name, "content": "{}"}}
        res = hook(capsys, monkeypatch, project, write_args)
        assert res is None or not denied(res)


def test_mode_raised_does_not_attribute_to_user_message_when_no_prompt(project, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "owner-2")
    code, res = ah(capsys, project, "init", "check the form in a browser", "--mode", "light")
    assert code == 0 and res["mode"] == "full"
    raised = res["mode_raised"]
    assert "in the task text" in raised
    assert "in the user's message" not in raised


def test_earlier_level_lightened_does_not_force_full_on_restart(project, capsys, monkeypatch):
    code, res = ah(capsys, project, "init", "fix styling in browser", "--mode", "light")
    assert code == 0 and res["mode"] == "full"
    project.task().teardown("remove")

    assert cli._earlier_level(project, "fix styling in browser") == "light"

    code, res = ah(capsys, project, "init", "explicit full task", "--mode", "full")
    assert code == 0 and res["mode"] == "full"
    project.task().teardown("remove")
    assert cli._earlier_level(project, "explicit full task") == "full"


def test_skim_output_preserves_short_output():
    short = "hello world\nstatus: ok\n"
    res = runs.skim_output(short, exit_code=0)
    assert res == short.rstrip()


def test_skim_output_compresses_passing_test_output():
    long_dots = ["rootdir: /proj", "collected 500 items"] + [f"tests/test_{i}.py . [100%]" for i in range(150)] + ["=== 500 passed in 12.5s ==="]
    raw = "\n".join(long_dots)
    res = runs.skim_output(raw, exit_code=0, budget_chars=500, max_lines=20)
    assert len(res) < len(raw)
    assert "... [" in res and "compressed (passed)]" in res
    assert "=== 500 passed in 12.5s ===" in res


def test_skim_output_extracts_pytest_failure_block():
    lines = ["collected 50 items"] + [f"test_{i}.py ." for i in range(40)] + [
        "=== FAILURES ===",
        "___ test_foo ___",
        "    assert 1 == 2",
        "E   AssertionError",
        "=== short test summary info ===",
        "FAILED test_foo - AssertionError",
        "=== 1 failed, 40 passed in 2.1s ==="
    ]
    raw = "\n".join(lines)
    res = runs.skim_output(raw, exit_code=1, budget_chars=1000, max_lines=20)
    assert "=== FAILURES ===" in res
    assert "AssertionError" in res
    assert "FAILED test_foo" in res
    assert "test_10.py ." not in res


def test_skim_output_extracts_traceback_and_exception():
    lines = [f"info line {i}" for i in range(50)] + [
        "Traceback (most recent call last):",
        "  File 'app.py', line 42, in <module>",
        "    main()",
        "TypeError: missing required argument",
        "exiting now"
    ]
    raw = "\n".join(lines)
    res = runs.skim_output(raw, exit_code=1, budget_chars=800, max_lines=20)
    assert "Traceback" in res
    assert "TypeError: missing required argument" in res


def test_skim_output_enforces_budget_ceiling():
    massive = "\n".join([f"repetitive log line {i} with lots of filler text" for i in range(500)])
    res = runs.skim_output(massive, exit_code=0, budget_chars=300)
    assert len(res) <= 300


def test_verify_run_records_skim_and_includes_in_summary(project, capsys):
    briefed(capsys, project)
    code, res = ah(capsys, project, "verify", "run", OK, "--for", "B1")
    assert code == 0
    assert "skim" in res["run"]
    assert "42" in res["run"]["skim"]
    assert "42" in res["run"]["tail"]
    summary = runs.summary(project.task())
    assert summary["ran"][0]["skim"] == res["run"]["skim"]


def test_skim_output_failure_boundary_preserves_first_line():
    lines = ["$ pytest tests/test_foo.py", "=== FAILURES ===", "def test_fail():", "    assert False"]
    res = runs.skim_output("\n".join(lines), exit_code=1)
    assert lines[0] in res
    assert "=== FAILURES ===" in res


def test_skim_output_error_indices_respects_max_lines():
    lines = ["header line 0", "header line 1"] + [f"Error: failure number {i}" for i in range(100)] + ["footer line"]
    res = runs.skim_output("\n".join(lines), exit_code=1, budget_chars=10000, max_lines=15)
    assert len(res.splitlines()) <= 20  # bounded by max_lines + minimal skip markers
    assert "header line 0" in res


def test_skim_output_fallback_respects_max_lines():
    lines = [f"unremarkable log line {i}" for i in range(100)]
    res = runs.skim_output("\n".join(lines), exit_code=2, budget_chars=5000, max_lines=10)
    assert len(res.splitlines()) <= 12
    assert "... [91 lines skipped] ..." in res


def test_prompts_render_skim_blocks(project, capsys, tmp_path):
    briefed(capsys, project)
    code, res = ah(capsys, project, "verify", "run", OK, "--for", "B1")
    assert code == 0
    dummy_res = tmp_path / "result.txt"
    dummy_res.write_text("def handle_webhook(): pass", encoding="utf-8")
    evidence.add(project.task(), dummy_res, "result")
    
    q_prompt = evidence.quality_prompt(project.task())["prompt"]
    assert "skim:" in q_prompt
    assert "42" in q_prompt

    from autoharness.catalog import Catalog
    c_prompt = evidence.critic_prompt(Catalog.load(), project.task())["prompt"]
    assert "skim:" in c_prompt
    assert "42" in c_prompt




