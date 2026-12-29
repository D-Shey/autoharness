"""Checks autoharness runs itself, and what teardown can honestly say was checked.

`verify run "<command>"` executes the check in the project root, decides pass or fail by its exit code,
keeps the whole output, and records the code version it ran on: the commit and a fingerprint of the
changed files (`evidence.tree_state`). A later edit makes the run stale, so a green run on old code
does not pass for a check of the code at teardown. What the agent only reports (`verify record`,
`check --pass` without `--run`, a review by itself) is kept apart from what autoharness saw.

    .autoharness/tasks/<id>/runs/<n>-<name>.log   output of each run
    task.json: "runs": [...]
"""

from __future__ import annotations

import ast
import ctypes
import functools
import hashlib
import os
import re
import signal
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path

from autoharness import state_primitives, transactions
from autoharness.env import HarnessError, Task

DEFAULT_TIMEOUT = 600
# one check must not be able to commit the whole machine, or keep every byte it prints
RUN_JOB_MEMORY = 8 * 1024 ** 3
MAX_RUN_CAPTURE = 2 * 1024 * 1024
_CREATE_SUSPENDED = 0x00000004
PRESERVE = "preserve"
VERDICTS = ("met", "partial", "missing", "contradicts")
# where a numbered item may start: `1 a; 2 b`, `intro: 1 a`, `1. a 2. b`, `Часть 1: a; Часть 2: b`
ITEM_PREFIX = r"(?:((?:часть|части|пункт[а-я]*|шаг[а-я]*|раздел[а-я]*|этап[а-я]*|part|step|item|section))\s+)?"
ITEM_START = re.compile(
    r"(^\s*|[;:]\s*|\s)" + ITEM_PREFIX + r"(\d+)([:.)\-]?)\s+",
    re.IGNORECASE,
)


# a command that exits 0 whatever the code does: a run of it shows nothing, so it does not count as a check
_TRIVIAL_PART = re.compile(r"\s*(true|:|exit(\s+0)?|cd\s+\S+|(echo|printf|Write-Output|Write-Host)(\s.*)?"
                           r"|cmd(\.exe)?\s+/c\s+exit\s+0)\s*", re.I)
# python -c with nothing in it that could fail: `pass`, `print("ok")`, `sys.exit(0)`
_TRIVIAL_PYTHON = re.compile(r"""\s*(python3?|py)(\.exe)?\s+(-\w+\s+)*-c\s+(["'])(\s*(pass|print\(\s*('[^']*'|"[^"]*"|\d*)\s*\)|import sys"""
                             r"""|(sys\.)?exit\(0?\))\s*;?)+\4\s*""", re.I)
_SEPARATORS = re.compile(r"&&|\|\||;")


def is_trivial(command: str) -> bool:
    """`true`, `exit 0`, `echo ok`, `python -c "pass"` and chains of them: a command that cannot fail."""
    if _TRIVIAL_PYTHON.fullmatch(command):
        return True
    if "|" in command.replace("||", ""):
        return False   # piped into something: that something may check
    return all(_TRIVIAL_PART.fullmatch(part) for part in _SEPARATORS.split(command))


def _is_shallow_expression(node: ast.expr) -> bool:
    """Classify if an expression inside `assert <expr>` is superficial (checks only existence/truthiness rather than properties)."""
    if isinstance(node, ast.Constant):
        return True  # assert True, assert 1
    if isinstance(node, ast.Name):
        return True  # assert x (just truthy)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return True  # assert not x
    if isinstance(node, ast.Attribute) and node.attr in ("called", "call_count"):
        return True  # assert mock.called without verifying arguments or return value
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("exists", "is_file", "isfile", "isdir"):
            return True
    if isinstance(node, ast.Compare):
        # assert x is not None
        if len(node.ops) == 1 and isinstance(node.ops[0], ast.IsNot):
            if isinstance(node.comparators[0], ast.Constant) and node.comparators[0].value is None:
                return True
        # assert len(x) > 0 or >= 1
        if isinstance(node.left, ast.Call) and isinstance(node.left.func, ast.Name) and node.left.func.id == "len":
            if len(node.comparators) == 1 and isinstance(node.comparators[0], ast.Constant):
                val = node.comparators[0].value
                if val in (0, 1) and isinstance(node.ops[0], (ast.Gt, ast.GtE, ast.NotEq)):
                    return True
        # assert "key" in container or assert "foo" not in text (pure token/key presence check without property/value assertions)
        if len(node.ops) == 1 and isinstance(node.ops[0], (ast.In, ast.NotIn)):
            if isinstance(node.left, ast.Constant):
                return True
            if isinstance(node.left, ast.Name) and any(k in node.left.id.lower() for k in ("id", "key", "tag", "token", "name", "field")):
                return True
        # assert mock.called == True / assert mock.called is True / assert mock.call_count >= 1
        if len(node.ops) == 1 and len(node.comparators) == 1:
            left_attr = isinstance(node.left, ast.Attribute) and node.left.attr in ("called", "call_count")
            right_const = isinstance(node.comparators[0], ast.Constant)
            right_attr = isinstance(node.comparators[0], ast.Attribute) and node.comparators[0].attr in ("called", "call_count")
            left_const = isinstance(node.left, ast.Constant)
            if (left_attr and right_const) or (right_attr and left_const):
                return True
        # assert 1 == 1, assert "a" == "a" (constant-only comparison hack)
        if isinstance(node.left, ast.Constant) and all(isinstance(c, ast.Constant) for c in node.comparators):
            return True
        # assert x != "" or assert x != [] (mere non-emptiness check)
        if len(node.ops) == 1 and isinstance(node.ops[0], ast.NotEq):
            if isinstance(node.comparators[0], (ast.Constant, ast.List, ast.Dict, ast.Set)):
                comp = node.comparators[0]
                if (isinstance(comp, ast.Constant) and comp.value in ("", b"")) or \
                   (isinstance(comp, (ast.List, ast.Dict, ast.Set)) and len(getattr(comp, 'elts', getattr(comp, 'keys', []))) == 0):
                    return True
    return False


def _constant_assertions(tree: ast.AST) -> set[int]:
    """Track literal expressions in straight-line code without executing user code."""
    found: set[int] = set()
    bodies = (getattr(block, field, None) for block in ast.walk(tree)
              for field in ("body", "orelse", "finalbody"))
    for body in bodies:
        if not isinstance(body, list) or not body:
            continue
        known: set[str] = set()
        math_names: set[str] = set()

        def fixed(expr: ast.expr) -> bool:
            if isinstance(expr, ast.Constant):
                return True
            if isinstance(expr, ast.Name):
                return expr.id in known
            if isinstance(expr, (ast.List, ast.Set, ast.Tuple)):
                return all(fixed(e) for e in expr.elts)
            if isinstance(expr, ast.Dict):
                return all(k is not None and fixed(k) and fixed(v) for k, v in zip(expr.keys, expr.values))
            if isinstance(expr, (ast.Compare, ast.BinOp, ast.UnaryOp, ast.BoolOp)):
                return all(fixed(x) for x in ast.iter_child_nodes(expr) if isinstance(x, ast.expr))
            if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute):
                obj = expr.func.value
                return (isinstance(obj, ast.Name) and obj.id in math_names
                        and expr.func.attr in {"degrees", "radians", "sqrt", "atan2", "hypot", "fabs"}
                        and not expr.keywords and all(fixed(x) for x in expr.args))
            return False

        for stmt in body:
            # Unknown calls can mutate arguments or aliased state, including in an assignment.
            if any(isinstance(n, ast.Call) and not fixed(n) for n in ast.walk(stmt)):
                known.clear()
                math_names.clear()
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                math_names.discard(stmt.target.id)
                if stmt.value and fixed(stmt.value):
                    known.add(stmt.target.id)
                else:
                    known.discard(stmt.target.id)
            elif isinstance(stmt, ast.Import):
                for alias in stmt.names:
                    name = alias.asname or alias.name.split(".")[0]
                    known.discard(name)
                    math_names.discard(name)
                    if alias.name == "math":
                        math_names.add(name)
            elif isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets):
                literal = fixed(stmt.value)
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        math_names.discard(target.id)
                        if literal:
                            known.add(target.id)
                        else:
                            known.discard(target.id)
            elif isinstance(stmt, ast.Assert):
                if fixed(stmt.test):
                    found.add(id(stmt))
            else:
                known.clear()
                math_names.clear()
            if any(isinstance(n, ast.NamedExpr) for n in ast.walk(stmt)):
                known.clear()
                math_names.clear()
    return found


def _evaluate_ast_substance(tree: ast.AST, label: str) -> tuple[bool, str]:
    """Inspect AST to determine if tests contain real structural assertions."""
    assert_nodes = []
    test_call_nodes = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert):
            assert_nodes.append(node)
        elif isinstance(node, ast.Call):
            func_name = ""
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                func_name = node.func.attr
            if func_name == "sleep" and (
                isinstance(node.func, ast.Name)
                or (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) and node.func.value.id == "time")
            ):
                return True, f"{label} calls time.sleep() inside a verify check (arbitrary sleep); use deterministic condition waits"
            if func_name.startswith("assert") or func_name in ("raises", "fail"):
                # Bare mock.assert_called() / assert_called_once() without args does not verify behavior/arguments
                if func_name in ("assert_called", "assert_called_once") and not node.args and not node.keywords:
                    continue
                test_call_nodes.append(node)

    total_checks = len(assert_nodes) + len(test_call_nodes)
    if total_checks == 0:
        return True, f"{label} contains no assertions or check statements"

    fixed = _constant_assertions(tree)
    shallow_count = sum(1 for n in assert_nodes if id(n) in fixed or _is_shallow_expression(n.test))
    if fixed and shallow_count == len(assert_nodes) and not test_call_nodes:
        return True, f"{label} contains only shallow checks or constant expressions. Compare measured output to expectations."
    if shallow_count == len(assert_nodes) and len(test_call_nodes) == 0:
        return True, f"{label} contains only shallow checks (file existence, token/key presence, or non-emptiness) without verifying structural invariants or properties"

    if fixed:
        lines = sorted(n.lineno for n in assert_nodes if id(n) in fixed)
        return False, f"{label}: constant-only assertions at lines {lines[:10]} do not measure output"
    return False, ""


def detect_hollow_check(command: str, root: Path | None = None) -> tuple[bool, str]:
    """Detect if a verification command/script performs only hollow, non-verifying checks."""
    cmd = command.strip()
    if is_trivial(cmd):
        return True, "command is trivial (cannot fail)"

    first_word = cmd.split()[0].lower() if cmd.split() else ""
    first_base = Path(first_word).stem.lower()
    if first_base in ("pytest", "cargo", "npm", "mvn", "gradle", "go", "ctest"):
        return False, ""

    py_match = re.search(r"\b(?:python3?|py)(?:\.exe)?[\"']?\s+", cmd, re.I)
    if not py_match:
        return False, ""

    rest = cmd[py_match.end():].strip()
    c_match = re.search(r"-c\s+(['\"])(.*?)\1", rest, re.DOTALL)
    if c_match:
        code_str = c_match.group(2)
        try:
            tree = ast.parse(code_str)
            return _evaluate_ast_substance(tree, "inline code")
        except SyntaxError:
            return False, ""

    tokens = [t.strip("\"'") for t in re.findall(r"""("[^"]*"|'[^']*'|[^\s]+)""", rest) if not t.startswith("-")]
    if not tokens:
        return False, ""
    script_token = tokens[0]
    if not script_token.endswith(".py"):
        return False, ""

    script_path = Path(script_token)
    if not script_path.is_absolute() and root:
        script_path = root / script_path

    if not script_path.is_file():
        return False, ""

    try:
        source = script_path.read_text("utf-8", errors="replace")
        tree = ast.parse(source)
        return _evaluate_ast_substance(tree, f"script `{script_token}`")
    except (OSError, SyntaxError):
        return False, ""


NOT_A_CHECK = ("`{command}` exits 0 whatever the code does, so it checks nothing and does not count as a check: "
               "run the command that tests the behavior")


# git's empty tree: the base for a repository with no commit yet, where every file counts as changed
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


_RASTER_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".ico"}


def _dir_tree_state(root: Path, max_files: int = 20_000, max_depth: int = 12) -> str:
    h = hashlib.sha256()
    ignored = {
        ".autoharness", ".git", "node_modules", "__pycache__", ".venv", "venv",
        ".pytest_cache", "AppData", "Application Data", "Library", "OneDrive",
    }
    resolved = root.resolve()
    if resolved == Path.home().resolve():
        return h.hexdigest()
    files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(resolved):
        rel_dir = Path(dirpath).relative_to(resolved)
        depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)
        if depth >= max_depth:
            dirnames[:] = []
            continue
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in ignored and not d.startswith(".") and not d.endswith(".egg-info")
        )
        for fn in sorted(filenames):
            p = Path(dirpath) / fn
            if p.suffix.lower() in _RASTER_EXTS:
                continue
            if not p.is_symlink():
                files.append(p)
                if len(files) >= max_files:
                    break
        if len(files) >= max_files:
            break
    for p in sorted(files, key=lambda x: x.relative_to(resolved).as_posix()):
        rel = p.relative_to(resolved).as_posix()
        try:
            st = p.stat()
            digest = hashlib.sha256(p.read_bytes()).hexdigest() if st.st_size < 10_000_000 else f"large:{st.st_size}"
            h.update(f"{rel}\0{digest}\n".encode("utf-8"))
        except OSError:
            continue
    return h.hexdigest()


def fingerprint(root: Path) -> dict | None:
    """The code version a run sees: HEAD and the state of every file changed since it. Outside git,
    hashes the project directory files."""
    try:
        try:
            head = state_primitives._git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}").decode().strip()
        except HarnessError:
            state_primitives._git(root, "rev-parse", "--git-dir")   # a repository, just no commit yet
            head = EMPTY_TREE
        return {"base_sha": head, "tree_state": state_primitives.tree_state(root, head)}
    except (HarnessError, OSError):
        try:
            return {"base_sha": "no-git", "tree_state": _dir_tree_state(root)}
        except OSError:
            return None


def is_fresh(item: dict, root: Path) -> bool | None:
    """Whether the code is still the version the run saw (committing it since does not count as a change);
    None when that cannot be told."""
    seen = item.get("fingerprint")
    if not seen:
        return None
    if seen.get("base_sha") == "no-git":
        try:
            return _dir_tree_state(root) == seen.get("tree_state")
        except OSError:
            return None
    try:
        return state_primitives.tree_state(root, seen["base_sha"]) == seen["tree_state"]
    except (HarnessError, OSError):
        return None


ERROR_MARKERS = (
    "Traceback (most recent call last):",
    "=== FAILURES ===",
    "=== ERRORS ===",
    "short test summary info",
    "FAILED",
    "AssertionError",
    "Error:",
    "Exception:",
    "fatal:",
    "SyntaxError:",
    "TypeError:",
    "ValueError:",
    "ImportError:",
    "ModuleNotFoundError:",
)


def skim_output(output: str, exit_code: int | None = 0, budget_chars: int = 2500, max_lines: int = 40) -> str:
    """Token-budgeted compression of run logs (inspired by skim).

    Extracts high-signal failure blocks and root-cause exceptions on error,
    or concise summaries on pass, discarding redundant passing dots and boilerplate.
    """
    if not output:
        return ""
    lines = output.rstrip().splitlines()
    if len(lines) <= max_lines and len(output) <= budget_chars:
        return output.rstrip()

    # If the command passed cleanly (exit 0)
    if exit_code == 0:
        summary_lines = [l for l in lines[-10:] if any(k in l for k in ("passed", "PASSED", "OK", "success", "100%"))]
        head_lines = lines[:2]
        if summary_lines:
            omitted = len(lines) - len(head_lines) - len(summary_lines)
            if omitted > 0:
                res = "\n".join(head_lines + [f"... [{omitted} lines compressed (passed)] ..."] + summary_lines)
                if len(res) <= budget_chars:
                    return res
        head = lines[:3]
        tail = lines[-5:]
        omitted = len(lines) - len(head) - len(tail)
        if omitted > 0:
            res = "\n".join(head + [f"... [{omitted} lines compressed] ..."] + tail)
        else:
            res = "\n".join(lines[-max_lines:])
        if len(res) > budget_chars:
            suffix = "\n... [budget]"
            cutoff = max(0, budget_chars - len(suffix))
            return res[:cutoff].rstrip() + suffix
        return res

    # If the command failed (exit != 0 or None)
    failure_start = -1
    for i, line in enumerate(lines):
        if "=== FAILURES ===" in line or "=== ERRORS ===" in line:
            failure_start = i
            break
        if "short test summary info" in line and failure_start == -1:
            failure_start = max(0, i - 10)

    if failure_start != -1:
        failure_block = lines[failure_start:]
        if len(failure_block) <= max_lines:
            header = [lines[0]] if failure_start > 0 else []
            omitted_msg = [f"... [omitted {failure_start - 1} setup/passing lines] ..."] if failure_start > 1 else []
            res = "\n".join(header + omitted_msg + failure_block)
        else:
            header = [lines[0]] if failure_start > 0 else []
            tail_block = failure_block[-max_lines:]
            omitted = len(lines) - len(header) - len(tail_block)
            res = "\n".join(header + [f"... [{omitted} lines compressed] ..."] + tail_block)
        if len(res) > budget_chars:
            suffix = "\n... [truncated to token budget]"
            cutoff = max(0, budget_chars - len(suffix))
            return res[:cutoff].rstrip() + suffix
        return res

    # General failure: scan for error markers and keep surrounding context
    error_indices = set()
    for i, line in enumerate(lines):
        if any(m in line for m in ERROR_MARKERS):
            for ctx in range(max(0, i - 2), min(len(lines), i + 4)):
                error_indices.add(ctx)

    if error_indices:
        selected = set(range(min(2, len(lines)))) | error_indices | set(range(max(0, len(lines) - 5), len(lines)))
        sorted_indices = sorted(selected)
        if len(sorted_indices) > max_lines:
            head_idx = [i for i in sorted_indices if i < 2]
            rem = max(0, max_lines - len(head_idx))
            sorted_indices = sorted(set(head_idx + sorted_indices[-rem:]))
        chunks = []
        last_idx = -1
        for idx in sorted_indices:
            if last_idx != -1 and idx > last_idx + 1:
                chunks.append(f"... [{idx - last_idx - 1} lines skipped] ...")
            chunks.append(lines[idx])
            last_idx = idx
        res = "\n".join(chunks)
        if len(res) > budget_chars:
            suffix = "\n... [truncated to token budget]"
            cutoff = max(0, budget_chars - len(suffix))
            return res[:cutoff].rstrip() + suffix
        return res

    head = lines[:2]
    tail_len = min(len(lines) - len(head), max(0, max_lines - len(head) - 1))
    tail = lines[-tail_len:] if tail_len > 0 else []
    omitted = len(lines) - len(head) - len(tail)
    if omitted > 0:
        res = "\n".join(head + [f"... [{omitted} lines skipped] ..."] + tail)
    else:
        res = "\n".join(lines[-max_lines:])
    if len(res) > budget_chars:
        suffix = "\n... [budget]"
        cutoff = max(0, budget_chars - len(suffix))
        return res[:cutoff].rstrip() + suffix
    return res


JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x200
_TH32CS_SNAPTHREAD = 0x00000004
_THREAD_SUSPEND_RESUME = 0x0002


class _THREADENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", ctypes.c_long),
        ("tpDeltaPri", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


@functools.lru_cache(maxsize=1)
def _win32_kernel32():
    if os.name != "nt":
        return None
    k32 = getattr(ctypes, "WinDLL")("kernel32", use_last_error=True)
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateJobObject.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenThread.restype = wintypes.HANDLE
    k32.ResumeThread.argtypes = [wintypes.HANDLE]
    k32.ResumeThread.restype = wintypes.DWORD
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
    k32.Thread32First.restype = wintypes.BOOL
    k32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(_THREADENTRY32)]
    k32.Thread32Next.restype = wintypes.BOOL
    return k32


def _resume_suspended(pid: int) -> None:
    """Resume threads of a process started with CREATE_SUSPENDED, after it is inside the job."""
    k32 = _win32_kernel32()
    if k32 is None:
        return
    snap = k32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if not snap or snap == wintypes.HANDLE(-1).value:
        return
    try:
        entry = _THREADENTRY32()
        entry.dwSize = ctypes.sizeof(_THREADENTRY32)
        ok = k32.Thread32First(snap, ctypes.byref(entry))
        while ok:
            if entry.th32OwnerProcessID == pid:
                thread = k32.OpenThread(_THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if thread:
                    k32.ResumeThread(thread)
                    k32.CloseHandle(thread)
            ok = k32.Thread32Next(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)


def _attach_kill_on_close_job(proc: subprocess.Popen[bytes], memory_limit: int | None = None) -> int | None:
    """Bind a Windows child to a job before it runs: the tree dies with the parent, and cannot commit the machine."""
    if os.name != "nt" or not getattr(proc, "_handle", None):
        return None
    try:
        k32 = _win32_kernel32()
        if k32 is None:
            return None
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if memory_limit:
            flags |= JOB_OBJECT_LIMIT_JOB_MEMORY | JOB_OBJECT_LIMIT_PROCESS_MEMORY
            info.JobMemoryLimit = memory_limit
            info.ProcessMemoryLimit = memory_limit
        info.BasicLimitInformation.LimitFlags = flags
        if not k32.SetInformationJobObject(
            job, JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info),
        ):
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k32.SetInformationJobObject(
                job, JOB_OBJECT_EXTENDED_LIMIT_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info),
            ):
                k32.CloseHandle(job)
                return None
        if not k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(getattr(proc, "_handle")))):
            k32.CloseHandle(job)
            return None
        return int(job)
    except (OSError, AttributeError, ValueError):
        return None


def _close_job_handle(job_handle: int | None) -> None:
    if os.name == "nt" and job_handle:
        try:
            k32 = _win32_kernel32()
            if k32 is not None:
                k32.CloseHandle(wintypes.HANDLE(job_handle))
        except OSError:
            pass


def _kill_process_tree(proc: subprocess.Popen[bytes], job_handle: int | None = None) -> None:
    """Terminate `proc` and all of its descendant processes across Windows and POSIX."""
    if os.name == "nt":
        if job_handle:
            try:
                k32 = _win32_kernel32()
                if k32 is not None:
                    k32.TerminateJobObject(wintypes.HANDLE(job_handle), 1)
            except OSError:
                pass
        if proc.poll() is None:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass
    else:
        if proc.poll() is None:
            try:
                getattr(os, "killpg")(proc.pid, getattr(signal, "SIGKILL"))
            except (ProcessLookupError, PermissionError, OSError):
                pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


def _drain_capped(stream, limit: int) -> bytes:
    """Read a pipe to EOF, keeping at most `limit` bytes so a noisy command cannot fill RAM."""
    if stream is None:
        return b""
    head = bytearray()
    tail = bytearray()
    omitted = 0
    half = max(1, limit // 2)
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        if len(head) < half:
            take = half - len(head)
            head += chunk[:take]
            chunk = chunk[take:]
        if not chunk:
            continue
        tail += chunk
        if len(tail) > half:
            omitted += len(tail) - half
            del tail[:len(tail) - half]
    if omitted <= 0:
        return bytes(head + tail)
    note = f"\n... [{omitted} bytes omitted] ...\n".encode("ascii")
    return bytes(head) + note + bytes(tail)


# cmd.exe toggles its quote state even at a backslash-escaped quote. This can
# redirect a Python comparison into a file and turn a failing assertion green.
# It can also stop at the first newline before the check runs.
# Only bypass the shell for one complete Python invocation, with no trailing
# pipeline, redirection or second command. Pass the original Windows argv text.
_WINDOWS_INLINE_PYTHON = re.compile(
    r'(?P<exe>"(?:[^"\r\n]*[\\/])?(?:python3?|py)(?:\.exe)?"|'
    r'(?:[^\s"&|<>^%]*[\\/])?(?:python3?|py)(?:\.exe)?)'
    r'(?:\s+-(?:[A-Za-z0-9.]+|X\s+[\w=.]+))*\s+-c\s+"(?:[^"\\]|\\.)*"',
    re.IGNORECASE | re.DOTALL,
)


def _direct_python_check(command: str) -> re.Match[str] | None:
    if os.name == "nt" and any(marker in command for marker in (r'\"', "\n", "\r")):
        return _WINDOWS_INLINE_PYTHON.fullmatch(command.strip())
    return None


def _run_shell_command(command: str, cwd: Path, timeout: float,
                       memory_limit: int | None = None) -> tuple[int | None, bytes, bool]:
    """Execute `command` in its own process group/job and reap the tree on exit, timeout, or parent death.

    On Windows the process is created suspended and placed in the job before it runs, so `cmd /c`
    cannot spawn pytest (or uv) outside the job. A cancelled or timed-out check then takes the
    grandchildren with it instead of leaving them on the CPU. The job also refuses to commit more
    than `memory_limit` bytes, and only a capped slice of the output is kept.
    """
    popen_kw: dict = {
        "shell": True,
        "cwd": cwd,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    suspended = False
    if os.name == "nt":
        if direct := _direct_python_check(command):
            # With shell=False Windows resolves relative programs from the parent
            # process directory, which may differ from the project being checked.
            exe = direct["exe"].strip('"')
            if "/" in exe or "\\" in exe:
                path = cwd / exe
                popen_kw["executable"] = str(path if path.suffix else path.with_suffix(".exe"))
            popen_kw["shell"] = False
            command = command.strip()
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | _CREATE_SUSPENDED
        suspended = True
        if memory_limit is None:
            memory_limit = RUN_JOB_MEMORY
    else:
        popen_kw["start_new_session"] = True
        memory_limit = None
    proc = subprocess.Popen(command, **popen_kw)
    job_handle: int | None = None
    stdout_box: list[bytes] = []
    stderr_box: list[bytes] = []

    def _read(stream, box: list[bytes]) -> None:
        try:
            box.append(_drain_capped(stream, MAX_RUN_CAPTURE))
        except (OSError, ValueError):
            box.append(b"")

    try:
        job_handle = _attach_kill_on_close_job(proc, memory_limit)
        threads = [
            threading.Thread(target=_read, args=(proc.stdout, stdout_box), daemon=True),
            threading.Thread(target=_read, args=(proc.stderr, stderr_box), daemon=True),
        ]
        for thread in threads:
            thread.start()
        if suspended:
            _resume_suspended(proc.pid)
        timed_out = False
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_process_tree(proc, job_handle)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for thread in threads:
            thread.join(timeout=5)
        output = (stdout_box[0] if stdout_box else b"") + (stderr_box[0] if stderr_box else b"")
        return (None if timed_out else proc.returncode), output, timed_out
    except BaseException:
        _kill_process_tree(proc, job_handle)
        try:
            proc.wait(timeout=1)
        except (subprocess.TimeoutExpired, OSError):
            pass
        raise
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
        _close_job_handle(job_handle)


def parse_purposes(raw: str) -> list[str]:
    """Parse single or comma-separated `--for` targets (e.g. 'B1,B2,E1' or 'preserve')."""
    out: list[str] = []
    for part in (raw or "").split(","):
        tok = part.strip()
        if not tok:
            continue
        norm = PRESERVE if tok.lower() == PRESERVE else tok
        if norm not in out:
            out.append(norm)
    return out


def has_external_path_reference(command: str, root: Path) -> bool:
    """Return True if `command` references paths outside `root`, inline file I/O, or external DBs (fail-closed)."""
    import shlex
    if re.search(r"\b(?:open|Path|read_text|read_bytes|sqlite3\.connect)\s*\(", command):
        return True
    try:
        tokens = shlex.split(command, posix=(os.name != "nt"))
    except ValueError:
        tokens = command.split()
    root_resolved = root.resolve()
    for raw_tok in tokens:
        tok = raw_tok.strip("\"'`,;")
        if not tok or tok.startswith("-"):
            continue
        if tok.lower().endswith((".db", ".sqlite", ".sqlite3")):
            return True
        if ".." in Path(tok).parts:
            return True
        if re.match(r"^[A-Za-z]:[/\\]", tok) or (tok.startswith("/") and len(tok) > 1):
            try:
                cand = Path(tok).resolve()
                if cand != root_resolved and root_resolved not in cand.parents:
                    return True
            except OSError:
                return True
    return False


def execution_sources(items: list[dict]) -> dict[int, int]:
    """Resolve even legacy cache chains to the run that executed the command."""
    sources: dict[int, int] = {}
    for item in items:
        if "n" in item:
            sources[item["n"]] = sources.get(item.get("memoized_from", -1), item["n"])
    return sources


def rejected_links(info: dict, sources: dict[int, int]) -> set[tuple[int, str]]:
    """Apply a verdict only to the requirements reviewed for that execution."""
    links = {r["n"]: parse_purposes(r.get("for", "")) or [""] for r in info.get("runs", []) if "n" in r}
    rejected: set[tuple[int, str]] = set()
    for review in info.get("reviews", []):
        for key, verdict in review.get("runs_judged", {}).items():
            if not str(key).isdecimal() or int(key) not in sources:
                continue
            n = int(key)
            for purpose in links[n]:
                pair = (sources[n], purpose)
                if verdict == "does not check":
                    rejected.add(pair)
                elif verdict == "checks":
                    rejected.discard(pair)
    return rejected


def unresolved_hollow(items: list[dict]) -> list[dict]:
    """A substantive passing rerun supersedes weak checks for the same requirements."""
    verified: set[str] = set()
    unresolved: list[dict] = []
    for item in reversed(items):
        purposes = set(parse_purposes(item.get("for", ""))) or {""}
        if item.get("hollow_check"):
            if not purposes <= verified:
                unresolved.append(item)
        elif item.get("passed") and not item.get("trivial"):
            verified.update(purposes)
    return list(reversed(unresolved))


def find_memoized_run(items: list[dict], command: str, root: Path) -> dict | None:
    """Return a prior passing non-hollow run with identical command and working-tree fingerprint."""
    # Older Windows runs of these commands may have stopped before their assertions.
    if _direct_python_check(command) or has_external_path_reference(command, root):
        return None
    fp = fingerprint(root)
    for r in reversed(items):
        if r.get("command") != command or r.get("memoized_from"):
            continue
        if (
            r.get("passed") is True
            and not r.get("trivial")
            and not r.get("hollow_check")
            and r.get("fingerprint") == fp
            and r.get("log")
            and Path(r["log"]).is_file()
        ):
            return r
        # A newer failure or changed fingerprint supersedes the older pass.
        return None
    return None


def run(task: Task, command: str, name: str = "", purpose: str = "", timeout: float = DEFAULT_TIMEOUT,
        redact: bool = True, use_cache: bool = True) -> dict:
    """Run `command` in the project root through the shell and record it. Passed means exit code 0."""
    if not command.strip():
        raise HarnessError("give the command to run, e.g. `autoharness verify run \"pytest -q\"`")
    root = task.project.root
    name = name or command.split()[0]
    safe_command = command
    if redact:
        from autoharness import secrets
        safe_command = secrets.redact_secrets(command)
    from autoharness.hooks import write_lock
    if use_cache:
        with write_lock(task.project, task):
            items = task.info().get("runs", [])
            cached = find_memoized_run(items, safe_command, root)
            sources = execution_sources(items)
            rejected = rejected_links(task.info(), sources)
            if cached is not None and not any((cached["n"], p) in rejected
                                              for p in parse_purposes(purpose) or [""]):
                n = len(items) + 1
                item = {
                    "n": n, "name": name, "command": safe_command, "for": purpose,
                    "exit": 0, "passed": True, "seconds": 0.0, "log": cached["log"],
                    "fingerprint": cached["fingerprint"], "skim": cached.get("skim", ""),
                    "memoized_from": cached["n"],
                    **({"check_warning": cached["check_warning"]} if cached.get("check_warning") else {}),
                    "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
                task._update_info(runs=items + [item])
                task.log(f"run #{n} `{safe_command}`" + (f" for {purpose}" if purpose else "")
                         + f": passed (memoized from run #{cached['n']})")
                return item | {"tail": cached.get("skim", "")}
    started = time.monotonic()
    # the project lock is not held while the check runs (a test suite may take minutes): only for the record
    code, raw, timed_out = _run_shell_command(command, root, timeout)
    seconds = round(time.monotonic() - started, 2)
    output = raw.decode("utf-8", "replace")
    if redact:
        from autoharness import secrets
        output = secrets.redact_secrets(output)
    with write_lock(task.project, task):
        items = task.info().get("runs", [])
        n = len(items) + 1
        return _record(task, items, n, safe_command, name, purpose, code, timed_out, seconds, output)


def compute_failure_signature(output: str, exit_code: int | None) -> str:
    """Normalize a failing command output into a stable 16-char hash for stagnation detection."""
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    anchors = [
        ln for ln in lines
        if re.search(r"(?:Error|Exception|FAILED|AssertionError|Traceback)", ln)
    ]
    core = "\n".join(anchors[-4:] if anchors else lines[-4:])
    core = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", core)
    core = re.sub(r"[A-Za-z]:\\[^\s'\"]+|/tmp/[^\s'\"]+", "<PATH>", core)
    core = re.sub(r"\d+\.\d+s", "<TIME>", core)
    payload = f"exit={exit_code}\n{core}".encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()[:16]


def detect_run_stagnation(items: list[dict], purpose: str, failure_sig: str) -> bool:
    """Return True if the immediately preceding failed run for an overlapping `--for` target had the same signature."""
    if not failure_sig:
        return False
    targets = set(parse_purposes(purpose))
    for r in reversed(items):
        if r.get("passed"):
            continue
        r_targets = set(parse_purposes(r.get("for", "")))
        if targets and r_targets and not (targets & r_targets):
            continue
        return r.get("failure_signature") == failure_sig
    return False


def _record(task: Task, items: list, n: int, command: str, name: str, purpose: str, code: int | None,
            timed_out: bool, seconds: float, output: str) -> dict:
    root = task.project.root
    dest = task.dir / "runs"
    dest.mkdir(exist_ok=True)
    log = dest / f"{n:02d}-{re.sub(r'[^A-Za-z0-9_.-]', '_', name)[:40]}.log"
    log.write_text(f"$ {command}\n# exit {code}{' (timed out)' if timed_out else ''}, {seconds}s\n\n{output}",
                   "utf-8")
    # taken after the run: a check that writes tracked files (formatters, snapshots) is judged on what it left
    skimmed = skim_output(output, exit_code=code, budget_chars=2500, max_lines=40)
    hollow, hollow_reason = detect_hollow_check(command, root=root)
    failure_ctx = None
    failure_sig = ""
    stagnated = False
    if code != 0:
        from autoharness import sentinel
        failure_ctx = sentinel.capture_failure_context(
            purpose or name,
            command,
            code if code is not None else -1,
            output,
        )
        failure_sig = compute_failure_signature(output, code)
        stagnated = detect_run_stagnation(items, purpose, failure_sig)
    item = {"n": n, "name": name, "command": command, "for": purpose, "exit": code, "passed": code == 0,
            "seconds": seconds, "log": str(log), "fingerprint": fingerprint(root),
            "skim": skimmed,
            "time": time.strftime("%Y-%m-%dT%H:%M:%S")} | ({"timed_out": True} if timed_out else {}) \
           | ({"trivial": True} if is_trivial(command) else {}) \
           | ({"hollow_check": True, "hollow_reason": hollow_reason} if hollow else {}) \
           | ({"failure_capture": failure_ctx} if failure_ctx else {}) \
           | ({"failure_signature": failure_sig} if failure_sig else {}) \
           | ({"stagnation_detected": True} if stagnated else {})
    if hollow_reason and not hollow:
        item["check_warning"] = hollow_reason
    from autoharness import recovery
    if context := recovery.describe(command, output, root):
        item["python_context"] = context
    task._update_info(runs=items + [item])
    task.log(f"run #{n} `{command}`" + (f" for {purpose}" if purpose else "")
             + f": {'passed' if item['passed'] else 'failed'} (exit {code})"
             + (f" [HOLLOW CHECK: {hollow_reason}]" if hollow else ""))
    return item | {"tail": skimmed}


def latest_for(task: Task, purpose: str) -> dict | None:
    found = [r for r in task.info().get("runs", []) if purpose in parse_purposes(r.get("for", ""))]
    return found[-1] if found else None


def brief_items(brief: dict) -> list[dict]:
    """The brief's goal and what it must preserve, split into numbered items: B1, B2, ... for the goal,
    C1, C2, ... for decomposed components, P1, P2, ... for what must keep working, E1, E2, ... for what the person who asked expects where the task
    leaves a choice open."""
    out = []
    for prefix, key in (("B", "goal"), ("C", "components"), ("P", PRESERVE), ("E", "expects")):
        parts, expected = [], 1
        text = brief.get(key) or ""
        if key in ("expects", "components"):   # one choice/component per `;`, and `none: ...` names no choice
            text = "" if re.match(r"\s*none\s*:", text, re.IGNORECASE) else "\n".join(text.split(";"))
        for line in text.splitlines():
            found, expected = _numbered(line, expected)
            parts += found
        out += [{"id": f"{prefix}{i}", "text": p} for i, p in enumerate(parts, 1)]
    return out


def _numbered(line: str, expected: int) -> tuple[list[str], int]:
    """A line split at its numbered items: only at the next number in turn (1, 2, 3, ... across lines), so
    `retry up to 3. Then` stays whole. Text before the first number (an introduction) is an item of its own."""
    cuts: list[tuple[int, int]] = []
    for m in ITEM_START.finditer(line):
        before, prefix, number, mark = m.groups()
        if int(number) == expected and (prefix or mark or m.start() == 0 or before.strip() in (";", ":") or (expected > 1 and cuts)):
            cuts.append((m.start(), m.end()))
            expected += 1
    if not cuts:
        return ([line.strip(" ;:")] if line.strip(" ;:") else []), expected
    pieces = [line[:cuts[0][0]]] + [line[end:(cuts[i + 1][0] if i + 1 < len(cuts) else len(line))]
                                    for i, (_, end) in enumerate(cuts)]
    return [p.strip(" ;:") for p in pieces if p.strip(" ;:")], expected


def problems(task: Task) -> list[str]:
    """Teardown blockers: the brief asked to preserve something and no fresh passing run shows it was."""
    brief = task.info().get("brief", {})
    if not brief.get(PRESERVE):
        return []
    last = latest_for(task, PRESERVE)
    how = (f"run the regression check with `autoharness verify run \"<command>\" --for {PRESERVE}` "
           f"(the brief says to preserve: {brief[PRESERVE]})")
    if not last:
        return [f"nothing shows that what the brief preserves still works: {how}"]
    if last.get("trivial"):
        return [NOT_A_CHECK.format(command=last["command"]) + f" (run #{last['n']}): {how}"]
    if not last["passed"]:
        return [f"the regression check failed (run #{last['n']}, exit {last['exit']}, output in {last['log']}): "
                f"fix it and {how}"]
    if last.get("hollow_check"):
        return [f"run #{last['n']} is a hollow check ({last.get('hollow_reason')}): {how}"]
    if is_fresh(last, task.project.root) is False:
        return [f"the regression check (run #{last['n']}) passed on an older version of the code: {how} again"]
    return []


def changed_after_failing(items: list) -> dict[int, str]:
    """Passing runs whose check is not the one that failed before for the same brief item: the check may have
    been changed until it passed instead of the code. Run number -> what changed."""
    found: dict[int, str] = {}
    failed: dict[str, list[str]] = {}
    for r in items:
        purposes = parse_purposes(r.get("for", ""))
        if not purposes:
            continue
        for purpose in purposes:
            if not r["passed"]:
                failed.setdefault(purpose, [])
                if r["command"] not in failed[purpose]:
                    failed[purpose].append(r["command"])
            elif failed.get(purpose) and r["command"] not in failed[purpose]:
                found[r["n"]] = f"changed after it failed: was `{failed[purpose][-1]}`, now `{r['command']}`"
    return found


def summary(task: Task) -> dict:
    """What was actually checked, kept apart from what was only reported."""
    info, root = task.info(), task.project.root
    ran = []
    run_purposes: list[set[str]] = []
    changed = changed_after_failing(info.get("runs", []))
    # the latest critic's word on each run: one it found empty no longer counts for its item
    judged: dict[str, str] = {}
    for r in info.get("reviews", []):
        judged |= r.get("runs_judged", {})
    sources = execution_sources(info.get("runs", []))
    rejected = rejected_links(info, sources)
    for r in info.get("runs", []):
        fresh = is_fresh(r, root)
        purposes = set(parse_purposes(r.get("for", "")))
        run_purposes.append(purposes)
        empty = any((sources[r["n"]], p) in rejected for p in purposes or {""})
        critic_approved = judged.get(str(r["n"])) == "checks"
        hollow = bool(r.get("hollow_check")) and not critic_approved
        ran.append({"n": r["n"], "command": r["command"], "for": r.get("for", ""),
                    "passed": r["passed"], "code": {True: "current", False: "stale", None: "unknown"}[fresh]}
                   | ({"memoized_from": sources[r["n"]]} if r.get("memoized_from") else {})
                   | ({"check_warning": r["check_warning"]} if r.get("check_warning") else {})
                   | ({"not_a_check": True} if r.get("trivial") or empty else {})
                   | ({"hollow_check": True, "hollow_reason": r.get("hollow_reason", "")} if hollow else {})
                   | ({"critic": "does not check" if empty else "checks" if critic_approved else ""} if (empty or critic_approved) else {})
                   | ({"check_changed": changed[r["n"]]} if r["n"] in changed else {})
                   | ({"skim": r["skim"]} if r.get("skim") else {}))
    critics = [{"round": r["round"], "worst": r["worst"],
                "answer": ("run by autoharness: " + r["ran"]) if r.get("ran") else
                          "from the critic's answer file" if r.get("answer_id") else "retold by the agent"}
               for r in info.get("reviews", []) if r["by"] == "critic"]
    reported = [f"verify record {c['kind']}: {'passed' if c['passed'] else 'failed'} (evidence #{c['evidence']})"
                for c in info.get("checks", [])]
    reported += [f"arbiter check on `{a['part']}`: {'passed' if a['checked']['passed'] else 'failed'}: "
                 f"{a['checked']['result']}" for a in info.get("arbitrations", [])
                 if a.get("checked") and "run" not in a["checked"]]
    reported += [f"deviation from the arbiter check on `{a['part']}`: {d}" for a in info.get("arbitrations", [])
                 for d in (a.get("checked") or {}).get("deviations", [])]
    reported += [f"self review round {r['round']}: worst {r['worst']}"
                 for r in info.get("reviews", []) if r["by"] == "self"]
    covered = next((r for r in reversed(info.get("reviews", [])) if r.get("coverage")), None)
    coverage = dict(covered["coverage"]) if covered else {}
    judged_ev = next((e for e in info.get("evidence", []) if covered and e["n"] == covered["result"]), None)
    if judged_ev and "tree_state" in judged_ev and is_fresh({"fingerprint": judged_ev}, root) is False:
        # the critic judged a diff the code has moved on from: its verdicts are as stale as an old run
        coverage = {k: f"{v} (stale)" for k, v in coverage.items()}
    items = []
    for item in brief_items(info.get("brief", {})):
        targets = {item["id"]} | ({PRESERVE} if item["id"].startswith("P") else set())
        runs = [r for r, purposes in zip(ran, run_purposes, strict=True) if targets & purposes]
        good = [r for r in runs[-1:] if r["passed"] and r["code"] != "stale" and not r.get("not_a_check") and not r.get("hollow_check")]
        items.append({"id": item["id"], "text": item["text"],
                      "run": f"run #{good[-1]['n']} passed" if good else
                             f"run #{runs[-1]['n']} {_why_not(runs[-1])}" if runs else "",
                      "critic": coverage.get(item["id"], "")})
    unchecked = [i["id"] for i in items if not i["run"].endswith("passed") and i["critic"] != "met"]
    from autoharness import context_pruning
    return {"ran": ran, "executions": len(set(sources.values())), "cache_hits": len(ran) - len(set(sources.values())),
            "pruned_runs": context_pruning.prune_stale_runs(ran),
            "critic": critics, "reported_only": reported, "brief_items": items,
            "unchecked_items": unchecked,
            "unrequested": next((r["unrequested"] for r in reversed(info.get("reviews", []))
                                 if r.get("unrequested")), "")}


def _why_not(r: dict) -> str:
    if r.get("not_a_check"):
        return "not a check, says the critic" if r.get("critic") == "does not check" else "not a check"
    if r.get("hollow_check"):
        return f"hollow check: {r.get('hollow_reason', 'superficial')}"
    return "failed" if not r["passed"] else "stale"
