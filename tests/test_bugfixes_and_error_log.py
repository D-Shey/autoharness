"""Tests for error logging to .autoharness/errors.log and session-discovered bug fixes."""

from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import patch

from autoharness import answers, cli, lessons, stencil
from autoharness.env import Project, Task


def test_cli_error_logged_to_project_autoharness_log(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    # Trigger a HarnessError via CLI (teardown without an active task)
    rc = cli.main(["--project", str(tmp_path), "teardown"])
    assert rc == 1
    log_file = tmp_path / ".autoharness" / "errors.log"
    assert log_file.is_file()
    content = log_file.read_text("utf-8")
    assert "[cmd=teardown]" in content


def test_errors_log_records_task_id_kind_and_rotates(tmp_path: Path) -> None:
    from autoharness import errors_log
    tokens = errors_log.set_context(tmp_path, "brief", task_id="20261205-abc")
    try:
        log_path = errors_log.log_error("bad domain syntax", kind="validation", max_bytes=120)
        assert log_path is not None and log_path.is_file()
        first_text = log_path.read_text("utf-8")
        assert "[cmd=brief] [task=20261205-abc] [kind=validation] bad domain syntax" in first_text
        # Exceed 120 bytes to trigger rotation to errors.log.1
        errors_log.log_error("second long error message " * 5, kind="crash", max_bytes=120)
        errors_log.log_error("after rotation", kind="io", max_bytes=120)
        backup = tmp_path / ".autoharness" / "errors.log.1"
        assert backup.is_file()
        assert "after rotation" in log_path.read_text("utf-8")
    finally:
        errors_log.reset_context(tokens)


def test_lessons_ignores_system_and_task_notifications(tmp_path: Path) -> None:
    rc = cli.main(["--project", str(tmp_path), "init", "draw scene", "--mode", "full"])
    assert rc == 0
    proj = Project(tmp_path, "gemini")
    task = Task(proj, proj.active_id())
    lessons.note_user_message(task, '<SYSTEM_MESSAGE>\nTask id "abc/task-1" finished')
    lessons.note_user_message(task, 'The following is a <SYSTEM_MESSAGE> not actually sent by the user.')
    lessons.note_user_message(task, 'Task id "f580/task-67" finished with result:\nDuration: 26s')
    lessons.note_user_message(task, '[Message] timestamp=2026-12-05T15:11:57Z sender=subagent')
    assert lessons.user_messages(task) == []

    lessons.note_user_message(task, "make the neon purple brighter")
    msgs = lessons.user_messages(task)
    assert len(msgs) == 1
    assert msgs[0]["text"] == "make the neon purple brighter"


def test_answers_read_and_consume_from_stdin(tmp_path: Path) -> None:
    rc = cli.main(["--project", str(tmp_path), "init", "vet test", "--mode", "full"])
    assert rc == 0
    proj = Project(tmp_path, "gemini")
    task = Task(proj, proj.active_id())
    nonce = answers.issue(task, "vet", "mcp:playwright")
    raw = (
        f"ANSWER-ID: {nonce}\n"
        "PER CONSTRAINT: no generators - fits - browser server\n"
        "VERDICT: fits\n"
        "REASON: Playwright is a browser server.\n"
    )
    fake_stdin = io.TextIOWrapper(io.BytesIO(raw.encode("utf-8")), encoding="utf-8")
    with patch("sys.stdin", fake_stdin):
        ans = answers.read(task, Path("-"), "vet", "mcp:playwright")
    assert ans["verdict"] == "fits"
    assert ans["id"] == nonce
    kept_path = Path(answers.consume(task, ans))
    assert kept_path.is_file()
    assert f"ANSWER-ID: {nonce}" in kept_path.read_text("utf-8")


def test_stencil_check_logs_error_and_wireframe_mode_respected(tmp_path: Path) -> None:
    res = stencil.check_stencil("nonexistent_stencil", tmp_path / "missing.png", project_root=tmp_path)
    assert res["status"] == "error"
    assert "not found" in res["error"].lower()

    with patch("autoharness.stencil.subprocess.run") as mock_run:
        mock_run.return_value.returncode = 0
        mock_run.return_value.stdout = json.dumps({"dimensions": [100, 100], "grid_16x9": [[[0, 0, 0]] * 16] * 9})
        with patch("autoharness.stencil._same_interpreter", return_value=False):
            out = stencil._run_system_python_image_extract(tmp_path / "a.png", mode="wireframe")
        assert out is not None
        assert "grid_16x9" in out
        script_arg = mock_run.call_args[0][0][2]
        assert "mode = 'wireframe'" in script_arg
        assert 'if mode == "wireframe":' in script_arg
