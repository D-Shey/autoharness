from __future__ import annotations

import io
import json
from pathlib import Path

from autoharness import cli, hooks


def test_mixed_chain_subcommand():
    for tool, prefix in [("PowerShell", "Get-Command autoharness; "),
                         ("Bash", "which autoharness; AUTOHARNESS_AGENT=codex ")]:
        payload = {"command": prefix + "autoharness --agent codex init 'a\nb'\r\ngit status"}
        assert hooks._is_autoharness_call(tool, payload)
        assert hooks._autoharness_subcommand(tool, payload) == "init"
        assert hooks._autoharness_words(tool, payload)[-1] == "a\nb"


def test_codex_install_hook_project_and_user(tmp_path: Path, monkeypatch, capsys):
    # Preserve existing user hooks (e.g. SessionStart) when installing Codex hooks
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(parents=True)
    hooks_file = codex_dir / "hooks.json"
    hooks_file.write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi", "timeout": 3}]}]}}),
        encoding="utf-8",
    )

    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "install-hook"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["status"] == "installed"
    assert Path(res["settings"]) == hooks_file

    data = json.loads(hooks_file.read_text(encoding="utf-8"))
    assert "SessionStart" in data["hooks"]
    for ev in ("UserPromptSubmit", "PreToolUse", "Stop"):
        assert ev in data["hooks"]
        entry = data["hooks"][ev][-1]
        assert entry["hooks"][0]["timeout"] == hooks.CODEX_HOOK_TIMEOUT == 3
        assert hooks._our_hook_command(entry["hooks"][0]["command"])

    # Idempotent re-install
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "install-hook"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "already_installed"

    # Remove preserves non-autoharness hooks
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "install-hook", "--remove"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "removed"
    cleaned = json.loads(hooks_file.read_text(encoding="utf-8"))
    assert "SessionStart" in cleaned["hooks"]
    assert "PreToolUse" not in cleaned["hooks"]

    # --user targets ~/.codex/hooks.json
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "install-hook", "--user"]) == 0
    user_res = json.loads(capsys.readouterr().out)
    assert user_res["status"] == "installed"
    assert Path(user_res["settings"]) == fake_home / ".codex" / "hooks.json"
    assert (fake_home / ".codex" / "hooks.json").is_file()


def test_codex_hook_supports_thread_id_and_pretool_gate(tmp_path: Path, monkeypatch, capsys):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    # 1. UserPromptSubmit with Codex thread_id creates pending session state
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "thread_id": "codex-thread-42",
            "prompt": "build a full web scraper with Playwright",
        })),
    )
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
    out_prompt = json.loads(capsys.readouterr().out)
    assert "autoharness" in out_prompt["hookSpecificOutput"]["additionalContext"]

    # 2. PreToolUse Bash mutating/unsafe commands are denied while session is pending
    for blocked_cmd in (
        "echo hello",
        "rg foo > out.txt",
        "rg --pre=rm foo",
        "find . -delete",
        "find . -fprint0 out.txt",
        "sed -n '1w out.txt' README.md",
        "sort -o out.txt README.md",
        "uniq README.md out.txt",
        "git branch temp-branch",
        "git branch -D feat",
        "git reflog expire",
        "git diff --output=out.patch",
        "git remote update",
        "git remote set-head origin -a",
        "Get-Content .autoharness/integrity.key; autoharness status",
        "autoharness status && echo hi",
        "Get-Location | rm -rf x; git status",
        "rg foo && rm bar",
    ):
        monkeypatch.setattr(
            "sys.stdin",
            io.StringIO(json.dumps({
                "hook_event_name": "PreToolUse",
                "thread_id": "codex-thread-42",
                "tool_name": "Bash",
                "tool_input": {"command": blocked_cmd},
            })),
        )
        assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
        out_tool = json.loads(capsys.readouterr().out)
        assert out_tool["hookSpecificOutput"]["permissionDecision"] == "deny", blocked_cmd

    # 3. PreToolUse Bash & PowerShell safe read-only inspection commands are allowed while pending
    for tool_name, allowed_cmd in (
        ("Bash", "rg -n def src"),
        ("Bash", "nl -ba README.md | head -n 20"),
        ("Bash", "ls src && git status"),
        ("Bash", "git branch -a"),
        ("Bash", "find src -name '*.py'"),
        ("PowerShell", "Get-Content README.md"),
        ("PowerShell", "Get-Content .agents/skills/autoharness/SKILL.md -Raw; autoharness --agent zcode init \"test\""),
        ("PowerShell", "autoharness brief --goal \"review\"\ngit status --short; Get-ChildItem -Name; git log -6 --oneline"),
        ("PowerShell", "Get-Location; Get-ChildItem -Force | Format-Table Name,Length; git status --short --branch"),
        ("PowerShell", "Get-Content README.md | Select-String 'brief' -Context 0,10; Get-Command autoharness | Select-Object Source"),
        ("PowerShell", "Get-ChildItem src"),
        ("PowerShell", "Select-String -Pattern def src\\autoharness\\hooks.py"),
    ):
        monkeypatch.setattr(
            "sys.stdin",
            io.StringIO(json.dumps({
                "hook_event_name": "PreToolUse",
                "thread_id": "codex-thread-42",
                "tool_name": tool_name,
                "tool_input": {"command": allowed_cmd},
            })),
        )
        assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
        assert capsys.readouterr().out.strip() == "", allowed_cmd

    # 3b. Pure critical/opinion question does not put a fresh session into pending
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "thread_id": "codex-thread-qna",
            "prompt": "что думаешь о проекте если критически подойти может то все бред, может не хватает главнго может надо все переделывать или есть ключевые проблемы. Чего не хватает",
        })),
    )
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
    assert capsys.readouterr().out.strip() == ""
    assert hooks.session_state("codex-thread-qna").get("state") != "pending"

    # 3c. Question containing an action verb still triggers pending gating
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps({
            "hook_event_name": "UserPromptSubmit",
            "thread_id": "codex-thread-qna-work",
            "prompt": "что думаешь о проекте, исправь баг в хуках пожалуйста",
        })),
    )
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
    out_qna_work = json.loads(capsys.readouterr().out)
    assert "autoharness" in out_qna_work["hookSpecificOutput"]["additionalContext"]
    assert hooks.session_state("codex-thread-qna-work").get("state") == "pending"

    # 4. Foreign session cannot use read-only shell commands to bypass task handoff
    monkeypatch.setenv("CODEX_THREAD_ID", "codex-thread-owner")
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "init", "owner task"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps({
            "hook_event_name": "PreToolUse",
            "thread_id": "codex-thread-other",
            "tool_name": "Bash",
            "tool_input": {"command": "rg -n def src"},
        })),
    )
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
    out_foreign = json.loads(capsys.readouterr().out)
    assert out_foreign["hookSpecificOutput"]["permissionDecision"] == "deny"
    for command in ("autoharness init example; git status", "autoharness teardown\r\ngit status",
                    "Get-Command autoharness; git status", "autoharness status; git status"):
        event = {"hook_event_name": "PreToolUse", "thread_id": "codex-thread-other",
                 "tool_name": "PowerShell", "tool_input": {"command": command}}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
        assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
        assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecision"] == "deny"

    # 5. Stop event with Codex thread_id completes cleanly when no task is open
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(json.dumps({
            "hook_event_name": "Stop",
            "thread_id": "codex-thread-42",
        })),
    )
    assert cli.main(["--project", str(tmp_path), "--agent", "codex", "hook"]) == 0
    assert capsys.readouterr().out.strip() == ""
