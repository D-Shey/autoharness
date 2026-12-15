import os
import sys

import pytest

from autoharness import runs


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe redirection and Windows argv parsing")
@pytest.mark.parametrize("size,expected", [(1, 1), (2, 0)])
@pytest.mark.parametrize("exe", ["python", f'"{sys.executable}" -X utf8'])
def test_nested_python_check_preserves_comparison(tmp_path, size, expected, exe):
    command = exe + rf' -c "exec(\"assert len(range({size})) > 1 or False\")"'
    sentinel = tmp_path / "1"
    sentinel.write_bytes(b"untouched")
    rc, output, timeout = runs._run_shell_command(command, tmp_path, 15)
    assert not timeout
    assert sentinel.read_bytes() == b"untouched"
    assert rc == expected, output
    if expected:
        assert b"AssertionError" in output


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
def test_windows_explicit_shell_operators(tmp_path):
    cmd = 'python -c "print(42)" > answer.txt && echo done'
    rc, output, timeout = runs._run_shell_command(cmd, tmp_path, 15)
    assert not timeout and rc == 0 and b"done" in output
    assert (tmp_path / "answer.txt").read_text().strip() == "42"


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
def test_windows_multiline_check_reaches_assertion(tmp_path):
    cmd = 'python -c "from math import sqrt\nassert sqrt(9) == 4"'
    rc, output, timeout = runs._run_shell_command(cmd, tmp_path, 15)
    assert not timeout and rc == 1 and b"AssertionError" in output


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
def test_windows_truncated_checks_are_never_reused(tmp_path):
    cmd = 'python -c "from math import sqrt\nassert sqrt(9) == 4"'
    log = tmp_path / "previous.log"
    log.write_text("exit 0")
    previous = {"command": cmd, "passed": True, "log": str(log), "fingerprint": runs.fingerprint(tmp_path)}
    assert runs.find_memoized_run([previous], cmd, tmp_path) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows relative executable resolution")
@pytest.mark.parametrize("folder", [".venv", "local env"])
def test_relative_python_is_resolved_from_checked_project(tmp_path, folder):
    import venv
    venv.EnvBuilder(with_pip=False).create(tmp_path / folder)
    exe = (rf'"{folder}\Scripts\python.exe"' if " " in folder else rf'{folder}\Scripts\python')
    cmd = exe + ' -c "import sys\nprint(sys.prefix.encode().hex())\nassert len(sys.version) < 0"'
    rc, output, timeout = runs._run_shell_command(cmd, tmp_path, 15)
    assert not timeout and rc == 1 and b"AssertionError" in output
    assert str(tmp_path / folder).encode().hex().encode() in output.splitlines()
