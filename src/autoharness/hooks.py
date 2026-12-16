"""Session state, agent hooks, tool gating and session claiming."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

from autoharness import agents, evidence, lessons, library, recipes, reviewers, text
from autoharness.agent_tools import _agent_mcp_servers, _agent_skills, _skills_not_installed
from autoharness.commands.common import cli_ref
from autoharness.catalog import Catalog
from autoharness.env import GATEWAY_NAME, HarnessError, Project, Task
from autoharness import transactions

LEVELS = ("light", "full", "reviewed")
ARGS_FILE = "@"


def out(data) -> None:
    sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


HOOK_COMMAND = "autoharness hook"
HOOK_MIN_WORDS = 4
# tools that do work; reading and tool discovery stay open so the agent can look around
GATED_TOOLS = re.compile(r"^(Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell|mcp__.*)$")
PRE_TOOL_MATCHER = "Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell|Skill|mcp__.*"
# Antigravity CLI tools that do work, as the Claude Code tool each stands for (shell and MCP are mapped in _agy_event)
AGY_TOOLS = {"write_file": "Write", "edit_file": "Edit", "write_to_file": "Write",
             "replace_file_content": "Edit", "multi_replace_file_content": "Edit",
             "edit_notebook": "NotebookEdit", "run_command": "", "send_command_input": "", "call_mcp_tool": ""}
AGY_PRE_TOOL_MATCHER = "|".join(AGY_TOOLS)
AGY_USER_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
KIMI_PRE_TOOL_MATCHER = "Write|Edit|MultiEdit|NotebookEdit|Bash|PowerShell|Skill|shell|edit_file|write_file|mcp__.*"
KIMI_TOOLS = {"write_file": "Write", "edit_file": "Edit", "shell": "Bash"}


def session_file(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:80]
    return recipes.home() / "sessions" / f"{safe}.json"


def session_state(session_id: str) -> dict:
    try:
        return json.loads(session_file(session_id).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


PROMPT_KEPT = 20000   # the prompt a session started with: the user's own words, which the brief quotes


def set_session_state(session_id: str, **state) -> None:
    f = session_file(session_id)
    f.parent.mkdir(parents=True, exist_ok=True)
    transactions.atomic_write(f, json.dumps(state, ensure_ascii=False).encode("utf-8"))


# commands that change the active task: only the agent session that started it (or claimed it) runs them
OWNED = {"mode", "decision", "verify", "need", "add", "remove", "vet", "teardown", "evidence", "review", "critic",
         "approach", "arbiter", "arbitrate", "check", "brief"}
STALE_HOURS = 4   # a task nobody touched for this long is probably abandoned


def idle_hours(task: Task) -> float:
    """Hours since the task last changed (its log or its record)."""
    times = [p.stat().st_mtime for p in (task.dir / "harness.md", task.dir / "task.json") if p.exists()]
    return (time.time() - max(times)) / 3600 if times else 0.0


def handoff(task: Task, session_id: str) -> str:
    """What a session that does not own the active task is told instead of starting its own."""
    info = task.info()
    idle = idle_hours(task)
    log = [line for line in (task.dir / "harness.md").read_text("utf-8").splitlines() if line.startswith("- ")]
    stale = (f" Nothing happened in it for {idle:.0f} hours: it looks abandoned." if idle >= STALE_HOURS else
             f" It last changed {idle * 60:.0f} minutes ago, so the other session may still be working on it.")
    held = ("It does not hold this session's tools: go on with the user's request. This session may still "
            "neither start nor tear down a task while that one is active." if idle >= STALE_HOURS else
            "Tools that do work stay blocked for this session, and it may neither start nor tear down a task while "
            "that one is active.")
    return (f"autoharness: task {task.id} is active in this project and belongs to another agent session "
            f"({info.get('owner')}): \"{info.get('task', '')[:300]}\" (mode {info.get('mode', 'full')}"
            f"{', brief recorded' if info.get('brief') else ', no brief yet'}).{stale} Last steps: "
            + (" | ".join(log[-3:]) or "none") + f". {held} Read tracked source without claiming via `autoharness observe <path>`. Tell the user. If they want this session "
            f"to carry that task on (or its session is gone), run `autoharness claim {session_id} --reason "
            "\"<their words>\"` and continue from `autoharness status`.")


def check_owner(project: Project, task_id: str | None) -> None:
    """Refuse when the task belongs to another agent session than the one running this command. A command
    outside any agent session (the user's own terminal) or a task without an owner is not refused."""
    if not task_id:
        return
    task = Task(project, task_id)
    owner, me = task.info().get("owner"), my_session(project, task)
    if owner and me and owner != me and task.info().get("status") == "active":
        raise HarnessError(handoff(task, me))


def my_session(project: Project, task: Task | None = None) -> str:
    """The session id of the agent running this command: the one named with --agent, else the task's own agent,
    so a command that leaves out --agent is not taken for the outer agent whose shell started this one."""
    agent = project.agent_name or (task.info().get("agent") if task else None)
    return agents.session_id(agent=agent if isinstance(agent, str) else None)


@contextmanager
def write_lock(project: Project, task: Task | None = None):
    """The project lock, for a long command's writes (main holds it for every other command already)."""
    from autoharness import transactions
    with transactions.locked(project.root):
        if task is not None:
            active = project.active_id()
            # Standalone library users can record a run without a managed task lifecycle.
            if active != task.id and (active or task.info().get("status") or task.info().get("owner")):
                raise HarnessError("active task changed while the command was running")
            check_owner(project, task.id)
        yield


def cmd_claim(args, project, catalog):
    task = project.task()
    me = args.session_id or my_session(project, task)
    if not me:
        raise HarnessError("no agent session id in the environment: pass it, `autoharness claim <session id>`")
    info = task.info()
    previous = info.get("owner")
    mine = session_state(me)
    if os.environ.get(reviewers.ENV_FLAG) or (mine.get("state") == "reviewer"
                                              and mine.get("reviews") in _pending_answers(info)):
        raise HarnessError("this session was given a review prompt of this task: a reviewer answers it and does not "
                           "take the task over. Write the answer the prompt asks for and stop.")
    if previous == me:
        out({"status": "ok", "task_id": task.id, "owner": me, "next": "This session already owns the task."})
        return 0
    task._update_info(owner=me, claims=info.get("claims", []) + [
        {"from": previous, "to": me, "reason": args.reason or "", "time": time.strftime("%Y-%m-%dT%H:%M:%S")}])
    task.log(f"claimed by session {me} from {previous or 'no owner'}" + (f": {args.reason}" if args.reason else ""))
    out({"status": "ok", "task_id": task.id, "owner": me, "previous_owner": previous,
         "next": "This session owns the task now; the other session is refused if it goes on. Read "
                 "`autoharness status` and carry on from where the log stops."})
    return 0


_WORK_VERBS = re.compile(
    r"(?:\b(?:fix|bugfix|implement|refactor|build|create|add|update|edit|write|delete|remove|"
    r"commit|push|install|run|test|deploy|migrate|rewrite|change|modify|patch|debug|setup|configure)\b|"
    r"\b(?:исправ\w*|пофикс\w*|фикси\w*|допил\w*|передела\w*|перепиш\w*|реализ\w*|внедр\w*|"
    r"добав\w*|созда\w*|удал\w*|убер\w*|обнов\w*|напиш\w*|измен\w*|поменя\w*|настро\w*|"
    r"запуст\w*|провер\w*|протест\w*|закоммит\w*|запуш\w*|переустанов\w*|сдела\w*))",
    re.IGNORECASE,
)
_QUESTION_HINT = re.compile(
    r"(?:\?\s*$|\b(?:what|why|how|explain|describe|critique|opinion)\b|"
    r"что\s+думаешь|как\s+думаешь|почему|зачем|чего\s+не\s+хватает|что\s+не\s+так|"
    r"оцени|разбери|объясни|расскажи|критическ\w*)",
    re.IGNORECASE,
)


def _is_pure_question(prompt: str) -> bool:
    """Return True when the prompt asks for analysis/opinion/explanation with no request to edit or run code."""
    return bool(prompt.strip()) and not _WORK_VERBS.search(prompt) and bool(_QUESTION_HINT.search(prompt))


def hook_context(catalog: Catalog, prompt: str, session_id: str = "") -> str | None:
    """The reminder a prompt hook injects, or None for short replies or pure questions."""
    if len(text.words(prompt)) < HOOK_MIN_WORDS or _is_pure_question(prompt):
        return None
    caps = catalog.classify(prompt)
    listed = ("This task likely needs: " + "; ".join(f"{c.name} ({c.description})" for c, _ in caps) + ". "
              if caps else "")
    gate = (f" Tools that do work (Write, Edit, shell, MCP) stay blocked until `autoharness init` has run and "
            f"`autoharness brief` is recorded. Only if the user explicitly said not to "
            f"use autoharness, run `autoharness waive {session_id} --reason \"<their words>\"`." if session_id else "")
    return ("autoharness: invoke the `autoharness` skill as your first step, before producing anything. "
            + listed + "It works out what a good result looks like, which inputs are missing (references, docs, "
            "data), what the user's constraints are, and how the result will be verified." + gate)


# PowerShell reads these as quotes: a single one ends a '...' string, a double one a "..." string, and inside
# the other kind each is a plain character (`"the hero’s"`), as it always is in Bash
SMART_SINGLE, SMART_DOUBLE = "‘’‚‛", "“”„"
SMART_QUOTES = SMART_SINGLE + SMART_DOUBLE
SHELL_SPECIAL = set(";|&<>#(){}`")
# stderr into the output the agent reads, and read-only filters of that output: harmless in both shells
# an argument of such a filter: single-quoted, double-quoted with nothing either shell expands, or plain
# spaces and tabs only between the parts: a newline is a new command, never an argument
FILTER_ARG = r"""(?:'[^'\n]*'|"[^"\n$`\\]*"|[\w.,/\[\]-]+)"""
FILTER_OPTION = r"(?:-[a-zA-Z]+|--[a-z][a-z-]*(?:=" + FILTER_ARG + r")?)"
READ_ONLY_FILTER = (r"(?:(?:head|tail)(?:[ \t]+-[nc][ \t]*\+?\d+|[ \t]+-\d+)?"
                    r"|wc(?:[ \t]+-[lwcm]+)?"
                    r"|Select-Object(?:[ \t]+(?:-(?:First|Last|Skip)[ \t]+\d+|-(?:ExpandProperty|Property)[ \t]+" + FILTER_ARG + r"|-Unique|" + FILTER_ARG + r"))*"
                    r"|Select-String(?:[ \t]+" + FILTER_ARG + r")+"
                    r"|Sort-Object(?:[ \t]+(?:-(?:Descending|Unique|CaseSensitive)|-Property[ \t]+" + FILTER_ARG + r"|" + FILTER_ARG + r"))*"
                    r"|sort(?:[ \t]+(?:-[ruMnRhbfVz]+|--(?:reverse|unique|numeric-sort|ignore-case)))*"
                    r"|(?:Format-Table|ft|Format-List|fl)(?:[ \t]+(?:-(?:AutoSize|Wrap|HideTableHeaders)|-Property[ \t]+" + FILTER_ARG + r"|" + FILTER_ARG + r"))*"
                    r"|Measure-Object(?:[ \t]+(?:-(?:Average|Sum|Maximum|Minimum)|-Property[ \t]+" + FILTER_ARG + r"|" + FILTER_ARG + r"))*"
                    r"|findstr(?:[ \t]+/[a-zA-Z]+|[ \t]+-[a-zA-Z]+)*(?:[ \t]+" + FILTER_ARG + r")+"
                    r"|jq(?:[ \t]+" + FILTER_OPTION + r")*(?:[ \t]+" + FILTER_ARG + r")*"
                    r"|grep(?:[ \t]+" + FILTER_OPTION + r")*(?:[ \t]+" + FILTER_ARG + r")+"
                    r"|Out-String|ConvertFrom-Json)")
TRAILING_OUTPUT = re.compile(r"(?:[ \t]+2>(?:&1|/dev/null|\$null)|[ \t]*\|[ \t]*" + READ_ONLY_FILTER + r")*\Z",
                             re.IGNORECASE)
SEGMENT_READ_ONLY_PIPE = re.compile(r"\|[ \t]*" + READ_ONLY_FILTER + r"(?=[ \t]*(?:[;\r\n]|\Z))",
                                    re.IGNORECASE)
ENV_PREFIX = re.compile(r"^AUTOHARNESS_[A-Z_]+=")   # `AUTOHARNESS_AGENT=codex autoharness ...` in Bash
PLAIN_ESCAPED = re.compile(r"[\w/\\.:-]")   # after an unquoted `\`: a path, not an escape of anything special


def _plain_commands(command: str, bash: bool) -> list[list[str]] | None:
    """Split on unquoted newlines, `&&` or `;`, returning None for ambiguous shell expressions.
    Deliberately stricter than both shells (a `#`, unrecognized pipe
    or redirection outside quotes, `$'`, `@"`, and `$(` or a backtick anywhere but in single quotes, are
    refused outright), so that where the two disagree about quoting nothing slips through either. Only Bash
    gets `\\` line continuations and `\\"` inside double quotes; PowerShell reads a backslash literally."""
    commands, words, word, quote = [], [], None, None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = None
            elif ch in SMART_SINGLE:
                return None   # ends the string in PowerShell, not in Bash
            else:
                word = (word or "") + ch
        elif quote == '"':
            if ch == '"':
                quote = None
            elif ch in SMART_DOUBLE:
                return None   # ends the string in PowerShell, not in Bash
            elif ch == "\\" and bash and i + 1 < n:
                word = (word or "") + command[i + 1]   # Bash escapes the next character, `\"` and `\$(` included
                i += 1
            elif ch == "\\" and command[i + 1:i + 2] in ('"', "\\"):
                return None   # PowerShell does not escape the quote, so Bash reading would differ
            elif ch == "`" or command.startswith("$(", i):
                return None   # runs a command in Bash; a backtick escapes in PowerShell
            else:
                word = (word or "") + ch
        elif ch in "'\"":
            if command[i - 1:i] in ("$", "@"):
                return None   # $'...' and @"..." quote by other rules
            quote, word = ch, word or ""
        elif ch in " \t":
            if word is not None:
                words.append(word)
            word = None
        elif ch == "\\" and command[i + 1:i + 2] == "\n":
            if not bash:
                return None
            i += 1
            if word is not None:
                words.append(word)
            word = None
        elif ch == "\\" and not PLAIN_ESCAPED.match(command[i + 1:i + 2]):
            return None       # Bash would escape a quote or an operator here
        elif command.startswith("&&", i) or ch in ";\r\n":   # `;` and newlines separate commands in both shells
            if word is not None:
                words.append(word)
            if words:
                commands.append(words)
            words, word = [], None
            i += 1 if ch == "&" else 0
        elif ch == "|" and (words or word is not None) and (m_pipe := SEGMENT_READ_ONLY_PIPE.match(command, i)):
            if word is not None:
                words.append(word)
                word = None
            i = m_pipe.end() - 1
        elif ch in SHELL_SPECIAL or ch in SMART_QUOTES:
            return None   # outside quotes PowerShell starts a string at a smart quote; Bash does not
        else:
            word = (word or "") + ch
        i += 1
    if quote:
        return None
    if word is not None:
        words.append(word)
    return [*commands, words] if words or not commands else commands   # a trailing `;` ends nothing new


# data fed to one autoharness command on stdin, never run: a Bash heredoc with a single-quoted delimiter
# (no expansion), or a PowerShell single-quoted here-string piped into it
HEREDOC_START = re.compile(r"[ \t]<<[ \t]*'([A-Za-z_]\w*)'[ \t]*\r?\n")
HERE_STRING_START = re.compile(r"\A@'[ \t]*\r?\n")


def _without_stdin(tool: str, command: str) -> str:
    """The command without the data it is fed on stdin. The data ends where the shell ends it, at the first
    closing line, and nothing may follow that line: what did would run."""
    if tool == "Bash" and not (os.name == "nt" and HERE_STRING_START.match(command)):
        m = HEREDOC_START.search(command)
        if not m:
            return command
        lines = command[m.end():].split("\n")
        close = next((n for n, line in enumerate(lines) if line.rstrip("\r") == m.group(1)), None)
        if close is None or any(line.strip() for line in lines[close + 1:]):
            return command    # unclosed, or more after it: left for the plain-command check to refuse
        return command[:m.start()]
    m = HERE_STRING_START.match(command)
    if not m:
        return command
    end = re.search(r"\r?\n'@", command[m.end() - 1:])
    if not end:
        return command
    rest = command[m.end() - 1 + end.end():]
    pipe = re.match(r"[ \t]*\|[ \t]*(?=autoharness\s)", rest)
    return rest[pipe.end():] if pipe else command


def _is_openspec_command(words: list[str]) -> bool:
    """Detect OpenSpec CLI, npx openspec, or /opsx:* slash commands."""
    if not words:
        return False
    w0 = words[0].lower()
    if w0 in ("openspec", "openspec.exe", "openspec.ps1", "openspec.cmd", "opsx", "opsx.exe", "opsx.cmd"):
        return True
    if w0.startswith("/opsx:") or w0.startswith("opsx:"):
        return True
    if w0 == "npx" and len(words) > 1 and words[1].lower() in ("openspec", "@fission-ai/openspec"):
        return True
    return False


def _is_autoharness_call(tool: str, tool_input: dict, *, allow_reads: bool = True) -> bool:
    """Allow one CLI invocation or lookup with surrounding directory changes and safe reads."""
    if tool == "Skill":
        sk = str(tool_input.get("skill", "")).lower()
        return (
            sk.split(":")[-1] in ("autoharness", "openspec", "opsx")
            or sk.startswith("opsx:")
            or sk.startswith("openspec")
        )
    if tool not in ("Bash", "PowerShell"):
        return False
    command = TRAILING_OUTPUT.sub("", _without_stdin(tool, str(tool_input.get("command", "")).strip()))
    commands = _plain_commands(command, bash=tool == "Bash")
    if not commands:
        return False
    chain = _normalized_chain(tool, commands)
    if not allow_reads and any(c[:1] != ["cd"] for c in chain[:-1]):
        return False
    return _allowed_chain(command, chain)


def _normalized_chain(tool: str, commands: list[list[str]]) -> list[list[str]]:
    norm_cmds = []
    for c in commands:
        cur = list(c)
        while tool == "Bash" and cur and ENV_PREFIX.match(cur[0]):
            cur = cur[1:]
        norm_cmds.append(cur)
    return norm_cmds


def _allowed_chain(command: str, norm_cmds: list[list[str]]) -> bool:
    def _is_ah_cmd(c: list[str]) -> bool:
        return c[:1] == ["autoharness"] or _is_openspec_command(c)

    calls = sum(_is_ah_cmd(c) for c in norm_cmds)
    if calls > 1 or (not calls and not any(_looks_up_autoharness(c) for c in norm_cmds)):
        return False
    has_reader = any(_reads_only(c) for c in norm_cmds)
    if has_reader and KEY_FILE.search(command):
        return False
    return all(_is_ah_cmd(c) or _looks_up_autoharness(c) or (len(c) == 2 and c[0] == "cd")
               or _reads_only(c) for c in norm_cmds)


READERS = {"ls", "dir", "pwd", "tree", "cat", "head", "tail", "type", "nl", "wc", "file", "stat",
           "rg", "grep", "egrep", "fgrep", "findstr", "select-string", "sls",
           "which", "where", "where.exe", "readlink", "realpath", "basename", "dirname", "cut",
           "get-childitem", "gci", "get-location", "get-content", "gc", "get-item", "get-command", "gcm", "test-path", "resolve-path",
           "get-process", "gps", "ps", "tasklist", "get-ciminstance", "gcim", "get-wmiobject", "gwmi",
           "pgrep", "uptime", "free", "df"}
GIT_READERS = {"status", "log", "diff", "show", "ls-files", "branch", "remote", "rev-parse", "reflog", "grep", "describe"}
_GIT_BRANCH_SAFE_FLAGS = {"-a", "--all", "-r", "--remotes", "-v", "-vv", "--verbose", "--list", "--show-current"}
_FIND_UNSAFE_PREFIXES = ("-exec", "-ok", "-delete", "-fprint", "-fls")
CLEANUP_COMMANDS = {"taskkill", "taskkill.exe", "stop-process", "spps", "kill", "pkill"}
PROCESS_DIAGNOSTICS = {
    "get-process", "gps", "ps", "tasklist", "get-ciminstance", "gcim",
    "get-wmiobject", "gwmi", "pgrep", "uptime", "free", "df",
}


def _reads_only(words: list[str]) -> bool:
    """A listing, search, or reading of files/processes (`ls`, `rg`, `grep`, `Get-ChildItem`, `cat`,
    `git status`): inspection stays open before the brief, and these only read. Redirection and mutating
    flags/subcommands (`--output`, `--pre`, `git branch <name>`, `git reflog expire`) are refused."""
    if not words:
        return False
    head = Path(words[0]).name.lower()
    if head == "rg":
        return not any(w == "--pre" or w.startswith("--pre=") for w in words[1:])
    if head in READERS:
        return True
    if head == "find":
        return not any(w.lower().startswith(_FIND_UNSAFE_PREFIXES) for w in words[1:])
    if head == "git" and len(words) > 1:
        sub = words[1].lower()
        if sub not in GIT_READERS:
            return False
        args = words[2:]
        if any(a == "--output" or a.startswith("--output=") for a in args):
            return False
        if sub == "branch":
            return all(a in _GIT_BRANCH_SAFE_FLAGS for a in args)
        if sub == "reflog":
            return not args or args[0].lower() in {"show", "exists"}
        if sub == "remote":
            return not args or args[0].lower() in {"-v", "--verbose", "show", "get-url"}
        return True
    return False


def _is_readonly_shell_call(tool: str, tool_input: dict) -> bool:
    """Return True if a Bash/PowerShell tool call consists solely of safe read-only commands."""
    if tool not in ("Bash", "PowerShell") or not isinstance(tool_input, dict):
        return False
    command = TRAILING_OUTPUT.sub("", _without_stdin(tool, str(tool_input.get("command", "")).strip()))
    commands = _plain_commands(command, bash=tool == "Bash")
    if not commands:
        return False
    norm_cmds = []
    for c in commands:
        cur = list(c)
        while tool == "Bash" and cur and ENV_PREFIX.match(cur[0]):
            cur = cur[1:]
        norm_cmds.append(cur)
    return all(_reads_only(c) or (len(c) == 2 and c[0] == "cd") for c in norm_cmds) and any(_reads_only(c) for c in norm_cmds)


def _is_recovery_call(tool: str, tool_input: dict) -> bool:
    """Plain process-cleanup or git-rollback command (`Stop-Process`, `taskkill`, `kill`, `pkill`, `git restore`,
    `git checkout -- ...`) so an agent can always kill runaway test trees or roll back changes even when gated."""
    if tool not in ("Bash", "PowerShell"):
        return False
    command = TRAILING_OUTPUT.sub("", _without_stdin(tool, str(tool_input.get("command", "")).strip()))
    commands = _plain_commands(command, bash=tool == "Bash")
    if not commands:
        return False
    *prefix, last = commands
    while tool == "Bash" and last and ENV_PREFIX.match(last[0]):
        last = last[1:]
    if not all(len(c) == 2 and c[0] == "cd" for c in prefix) or not last:
        return False
    head = last[0].lower()
    if RECORDS.search(command) or KEY_FILE.search(command):
        return False
    if head in PROCESS_DIAGNOSTICS:
        return True
    if head in CLEANUP_COMMANDS and len(last) > 1:
        return True
    if head == "git" and len(last) >= 3:
        sub = last[1].lower()
        if sub == "restore":
            return True
        if sub == "checkout" and "--" in last[2:]:
            return True
    return False


def _looks_up_autoharness(words: list[str]) -> bool:
    """`Get-Command autoharness`, `which autoharness` and the like: they only say whether the CLI is there."""
    lookup = [w for w in words if not w.startswith("-") and w.lower() not in ("silentlycontinue", "ignore")]
    return (len(lookup) == 2 and lookup[1] == "autoharness"
            and lookup[0].lower() in ("get-command", "gcm", "which", "where", "where.exe", "type")) \
        or words == ["command", "-v", "autoharness"]


# The task records under .autoharness/ are written by autoharness only (config.json is the user's to edit).
# A write tool aimed there, or a shell command that plainly writes there, is denied; the seal on task.json
# catches what gets past this at teardown. A guard against shortcuts, not a sandbox.
RECORDS = re.compile(r"\.autoharness(?![\w.-])")
KEY_FILE = re.compile(r"integrity\.key", re.I)
_AT_COMMAND = r"(?:^|[;&|({\n]|&&|\|\|)\s*(?:sudo\s+)?"   # where a command word starts
SHELL_WRITES = [
    re.compile(r">>?\s*['\"]?[^\s'\";|&]*\.autoharness(?![\w.-])"),           # > .autoharness/x
    re.compile(_AT_COMMAND + r"tee\b[^|;&\n]*\.autoharness(?![\w.-])"),
    re.compile(_AT_COMMAND + r"sed\b[^|;&\n]*\s-i[^|;&\n]*\.autoharness(?![\w.-])"),
    re.compile(_AT_COMMAND + r"(cp|mv|rm|rmdir|ln|touch|truncate|install|rsync|dd|del|erase|copy|move|ren|rename)\b"
               r"[^|;&\n]*\.autoharness(?![\w.-])", re.I),
    re.compile(_AT_COMMAND + r"git[ \t]+(?:restore|checkout)\b[^|;&\n]*\.autoharness(?![\w.-])", re.I),
    re.compile(_AT_COMMAND + r"(Set-Content|Add-Content|Clear-Content|Out-File|New-Item|Remove-Item|Copy-Item|"
               r"Move-Item|Rename-Item|sc|ac|ni|ri|cpi|mi|rni)\b[^|;\n]*\.autoharness(?![\w.-])", re.I),
    re.compile(r"\|\s*(Set-Content|Add-Content|Out-File)\b[^|;\n]*\.autoharness(?![\w.-])", re.I),
    re.compile(r"open\([^)]*\.autoharness[^)]*['\"][wax]"),
    re.compile(r"(write_text|write_bytes|WriteAllText|WriteAllBytes|unlink|rmtree|os\.remove|json\.dump\b)"
               r"[\s\S]*\.autoharness(?![\w.-])|\.autoharness(?![\w.-])[\s\S]*"
               r"(write_text|write_bytes|WriteAllText|WriteAllBytes|unlink|rmtree|os\.remove|json\.dump\b)"),
]
# text a command only carries, not runs: a commit message, a heredoc fed to something other than an interpreter
_MESSAGE = re.compile(r"""(\s(?:-m|--message)[= ]?\s*)("(?:[^"\\]|\\.)*"|'[^']*')""")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n([\s\S]*?)^\s*\2\s*$", re.M)
_INTERPRETER = re.compile(r"\b(python[\d.]*|py|node|bash|sh|zsh|pwsh|powershell|ruby|perl|php|deno|bun|uv run)\b")


def _shell_code(command: str) -> str:
    """The command without the text it only carries, so a commit message about `.autoharness/` is not a write."""
    command = _MESSAGE.sub(r"\1''", command)

    def body(m: re.Match) -> str:
        line = command[command.rfind("\n", 0, m.start()) + 1:m.start()]
        return m.group(0) if _INTERPRETER.search(line) else m.group(0).replace(m.group(3), "")
    return _HEREDOC.sub(body, command)


RECORDS_DENIED = ("`.autoharness/` holds this task's records, and only autoharness writes them: record through its "
                  "commands (`evidence add`, `review`, `verify run`, `check`, `brief`, ...). Reading them is fine. "
                  "Teardown also checks the records against a seal, so an edit made around autoharness shows there. "
                  "If the user asked you to change a setting, `.autoharness/config.json` is theirs to edit.")
KEY_DENIED = "autoharness's integrity key seals the task records: it is not for tools to read or change."


def _is_args_file(path: Path | str) -> bool:
    """Whether a path is an arguments/brief payload file or in scratch: agents can write these to pass to CLI."""
    p = Path(path)
    name = p.name.lower()
    return (name in ("args.json", "brief.json", "payload.json")
            or name.endswith(".args.json") or name.endswith(".brief.json")
            or "scratch" in p.parts)


def _is_openspec_file(path: Path | str) -> bool:
    """Whether a path belongs to OpenSpec specifications, changes, or planning artifacts."""
    from autoharness import openspec
    return openspec.is_openspec_path(path)


def _path_values(tool_input: dict) -> list[str]:
    """The paths a write tool is aimed at: Claude Code's `file_path`/`notebook_path`, agy's `TargetFile` and the
    like (any argument whose name says path or file)."""
    return [v for k, v in tool_input.items()
            if isinstance(v, str) and v and re.search(r"path|file", k, re.I) and "\n" not in v]


def _writes_records(tool: str, tool_input: dict, root: Path) -> str | None:
    """Why this call is denied when it would write the task records or touch the integrity key, else None."""
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        state = (root / ".autoharness").resolve()
        for value in _path_values(tool_input):
            if KEY_FILE.search(value):
                return KEY_DENIED
            target = Path(value) if Path(value).is_absolute() else root / value
            try:
                target = target.resolve()
            except OSError:
                continue
            if (target == state or state in target.parents) and target != state / "config.json":
                if _is_args_file(target):
                    continue
                return RECORDS_DENIED
        return None
    if tool not in ("Bash", "PowerShell"):
        return None
    command = str(tool_input.get("command", ""))
    if KEY_FILE.search(command):
        return KEY_DENIED
    command = re.sub(r"\.autoharness[\\/](?:config\.json|args\.json|brief\.json|payload\.json|[^/\\]+\.(?:args|brief)\.json|scratch[\\/]\S+)", "", _shell_code(command))
    if RECORDS.search(command) and any(w.search(command) for w in SHELL_WRITES):
        return (RECORDS_DENIED + " For a mixed read and write, read via autoharness status first, "
                "then write the external report in a separate call.")
    return None


def _autoharness_words(tool: str, tool_input: dict) -> list[str]:
    """The words after `autoharness` in a call that `_is_autoharness_call` let through."""
    if tool not in ("Bash", "PowerShell"):
        return []
    command = TRAILING_OUTPUT.sub("", _without_stdin(tool, str(tool_input.get("command", "")).strip()))
    commands = _normalized_chain(tool, _plain_commands(command, bash=tool == "Bash") or [])
    return next((words[1:] for words in commands if words[:1] == ["autoharness"]), [])


# Flags that end a task on the user's word: the agent may pass them only after the user said something in the task
def _earlier_level(project, text: str) -> str | None:
    """The highest level this project started the same task text at before, if it did."""
    found = None
    for info_path in (project.state / "tasks").glob("*/task.json"):
        try:
            info = json.loads(info_path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if info.get("task", "").strip() != text.strip():
            continue
        # If an earlier task started as light and was only raised to full by the lightening rule,
        # its base level was light. The lightening rule will re-evaluate on its own at init.
        requested = info.get("requested")
        log = info_path.parent / "harness.md"
        was_lightened = (requested == "light" and (info.get("mode") == "full" or (
            log.is_file() and "light raised to full" in log.read_text("utf-8", errors="replace")))) or (
            requested is None and log.is_file() and "light raised to full" in log.read_text("utf-8", errors="replace"))
        if was_lightened and info.get("profile") != "reviewed":
            level = "light"
        else:
            level = "reviewed" if info.get("profile") == "reviewed" else info.get("mode", "full")
        if level in LEVELS and (found is None or LEVELS.index(level) > LEVELS.index(found)):
            found = level
    return found


def _routine(project, text: str) -> str | None:
    """Why a task is a routine the agent already knows how to do, or None: a skill it has is named in the task
    text, or this project ran the same task (times and other numbers aside) in light mode before."""
    # plugins bring generic skills (`pdf`, `debugging`) a task names in passing; the user's own are routines
    for skill_md in _agent_skills(project, plugins=False) + (list(library.root().glob("*/SKILL.md"))
                                                             if library.root().is_dir() else []):
        if re.search(rf"(?<![\w-]){re.escape(skill_md.parent.name)}(?![\w-])", text, re.IGNORECASE):
            return f"it names the skill `{skill_md.parent.name}` the agent has"
    same = re.sub(r"\d+", "#", " ".join(text.split()).lower())
    for info_path in (project.state / "tasks").glob("*/task.json"):
        try:
            info = json.loads(info_path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        # the level the agent asked for, not the one init raised it to: a routine raised once by mistake stays one
        requested = info.get("requested")
        if requested is None:   # recorded before `requested` was: the log says when light was raised
            log = info_path.parent / "harness.md"
            requested = ("light" if info.get("mode") == "light" or (log.is_file() and "light raised to full"
                                                                   in log.read_text("utf-8", errors="replace"))
                         else info.get("mode"))
        if (requested == "light" and info.get("profile") != "reviewed"
                and re.sub(r"\d+", "#", " ".join(str(info.get("task", "")).split()).lower()) == same):
            return "the same task was started light in this project before"
    return None


USER_FLAGS = ("--accepted", "--force")


def _user_flags(tool: str, tool_input: dict) -> list[str]:
    """The flags of USER_FLAGS a `teardown` call carries, `--accepted=...` included."""
    return [flag for flag in USER_FLAGS
            if any(w == flag or w.startswith(flag + "=") for w in _autoharness_words(tool, tool_input))]


def _autoharness_subcommand(tool: str, tool_input: dict) -> str | None:
    """The subcommand of an `autoharness ...` call that `_is_autoharness_call` let through (`init`, `teardown`)."""
    if tool not in ("Bash", "PowerShell"):
        return None
    words = _autoharness_words(tool, tool_input)
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in ("--agent", "--project", ARGS_FILE):
            skip = True
        elif not word.startswith("-"):
            return word
    return None


def _read_stdin_utf8() -> str:
    """Claude Code sends hook input as UTF-8. On Windows a piped stdin decodes with the ANSI code page
    (cp1251 and the like), which turns Cyrillic into mojibake holding `‚` or `„`: smart quotes that make
    every autoharness command with such an argument look unsafe."""
    buffer = getattr(sys.stdin, "buffer", None)
    return buffer.read().decode("utf-8-sig", "replace") if buffer else sys.stdin.read()


def _agy_prompt(transcript: str | None) -> str:
    """The user's latest request in an Antigravity CLI transcript (JSON lines, the request wrapped in tags)."""
    if not transcript:
        return ""
    p = Path(transcript)
    if p.name == "transcript.jsonl":
        full = p.with_name("transcript_full.jsonl")
        if full.exists():
            p = full
    request = ""
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    step = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if step.get("type") == "USER_INPUT":
                    content = step.get("content", "")
                    m = AGY_USER_REQUEST.search(content)
                    request = m.group(1) if m else content
                elif step.get("type") in ("SYSTEM_MESSAGE", "EPHEMERAL_MESSAGE"):
                    content = step.get("content", "")
                    m = re.search(r"content=(.+)$", content, re.DOTALL)
                    if m:
                        msg = m.group(1).strip()
                        if not request or "prompts" in msg or "critic" in msg or "vet" in msg or "arbiter" in msg:
                            request = msg
    except OSError:
        pass
    return request


def _agy_event(data: dict) -> dict | None:
    """An Antigravity CLI hook payload in the shape Claude Code sends, or None when there is nothing to do.
    agy has no prompt event: the first model call of a turn (PreInvocation, invocationNum 0) stands for it,
    with the prompt read from the transcript. Its shell runs PowerShell on Windows."""
    common = {
        "session_id": data.get("conversationId", ""),
        "cwd": (data.get("workspacePaths") or [""])[0],
        "transcriptPath": data.get("transcriptPath", ""),
    }
    if "toolCall" in data:
        call = data.get("toolCall") or {}
        name = call.get("name", "")
        call_args = call.get("args") or call.get("arguments") or {}
        if not call_args and isinstance(call.get("argumentsJson"), str):
            try:
                call_args = json.loads(call["argumentsJson"])
            except (ValueError, TypeError):
                call_args = {}
        if isinstance(call_args, str):
            try:
                call_args = json.loads(call_args)
            except (ValueError, TypeError):
                call_args = {}
        if not isinstance(call_args, dict):
            call_args = {}
        if name in ("run_command", "send_command_input"):
            tool = "PowerShell" if os.name == "nt" else "Bash"
            tool_input = {"command": call_args.get("CommandLine", "")} if name == "run_command" else {}
        elif name == "call_mcp_tool":
            tool, tool_input = f"mcp__{call_args.get('ServerName', '')}__{call_args.get('ToolName', '')}", {}
        else:
            tool, tool_input = AGY_TOOLS.get(name) or name, call_args
        return {**common, "hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
    if "terminationReason" in data or "executionNum" in data:
        if data.get("terminationReason") and data.get("terminationReason") != "NO_TOOL_CALL":
            return None
        return {**common, "hook_event_name": "Stop"}
    if data.get("invocationNum") != 0:
        return None
    prompt_text = _agy_prompt(data.get("transcriptPath")) or str(data.get("lastUserInput") or "")
    return {**common, "hook_event_name": "UserPromptSubmit", "prompt": prompt_text}


_CONTENT_WRITER_CMDS = {"set-content", "sc", "add-content", "ac", "out-file"}
_PATH_MUTATION_CMDS = {
    "rm", "mv", "cp", "touch", "truncate", "install", "tee", "del", "erase", "copy", "move", "ren", "rename",
    "clear-content", "new-item", "remove-item", "copy-item", "move-item", "rename-item", "ni", "ri", "cpi", "mi", "rni",
    "mkdir",
}
_SHELL_VALUE_FLAGS = {"-value", "-encoding", "-filter", "-include", "-exclude", "-itemtype", "-name", "-delimiter"}
_SHELL_PATH_FLAGS = {"-path", "-literalpath", "-filepath", "-destination"}
_INTERPRETER_CMDS = {"python", "python3", "py", "node", "powershell", "pwsh"}
_INLINE_WRITE_RE = re.compile(
    r"(?:open|Path|writeFile|writeFileSync|WriteAllText|WriteAllBytes)\(\s*['\"]([^'\"\n]+)['\"]"
)


def _split_shell_segments(command: str) -> list[str]:
    """Split a shell command on unquoted separators (`&&`, `||`, `;`, `|`, newline)."""
    segs: list[str] = []
    cur: list[str] = []
    quote: str | None = None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                cur.append(command[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            cur.append(ch)
            i += 1
        elif command.startswith(("&&", "||"), i):
            segs.append("".join(cur))
            cur = []
            i += 2
        elif ch in (";", "|", "\n"):
            segs.append("".join(cur))
            cur = []
            i += 1
        else:
            cur.append(ch)
            i += 1
    if cur:
        segs.append("".join(cur))
    return [s.strip() for s in segs if s.strip()]


def _tokenize_segment(seg: str) -> list[tuple[str, bool]]:
    """Split a single command segment into `(token_text, was_quoted)` outside quotes."""
    tokens: list[tuple[str, bool]] = []
    buf: list[str] = []
    quote: str | None = None
    quoted = False
    i, n = 0, len(seg)
    while i < n:
        ch = seg[i]
        if quote:
            if ch == "\\" and quote == '"' and i + 1 < n:
                buf.append(seg[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
            i += 1
        elif ch in ("'", '"'):
            quote = ch
            quoted = True
            i += 1
        elif ch in (" ", "\t", "\r"):
            if buf or quoted:
                tokens.append(("".join(buf), quoted))
                buf, quoted = [], False
            i += 1
        else:
            buf.append(ch)
            i += 1
    if buf or quoted:
        tokens.append(("".join(buf), quoted))
    return tokens


def _join_cd(base_dir: Path, target: str) -> str:
    if not base_dir.parts or Path(target).is_absolute():
        return target
    return (base_dir / target).as_posix()


def _extract_shell_write_targets(command: str, bash: bool) -> list[str]:
    """Extract target file paths from shell file-mutation commands, git restores, or inline script writes."""
    targets: list[str] = []
    base_dir = Path("")
    for seg in _split_shell_segments(command):
        for m in re.finditer(r"(?:^|[ \t])(?:1)?>>?[ \t]*['\"]?([^\s'\";|&]+)", seg):
            tok = m.group(1).strip()
            if tok and tok not in ("&1", "/dev/null", "$null"):
                targets.append(_join_cd(base_dir, tok))
        raw_toks = _tokenize_segment(seg)
        if not raw_toks:
            continue
        cmd = Path(raw_toks[0][0]).name.lower()
        if cmd == "cd" and len(raw_toks) >= 2:
            nxt = raw_toks[1][0]
            if not nxt.startswith("-"):
                p = Path(nxt)
                base_dir = p if p.is_absolute() else (base_dir / p)
            continue
        if cmd in _CONTENT_WRITER_CMDS:
            pos_path: str | None = None
            i = 1
            while i < len(raw_toks):
                w, q = raw_toks[i]
                lw = w.lower()
                if lw in _SHELL_PATH_FLAGS and i + 1 < len(raw_toks):
                    targets.append(_join_cd(base_dir, raw_toks[i + 1][0]))
                    i += 2
                elif lw in _SHELL_VALUE_FLAGS and i + 1 < len(raw_toks):
                    i += 2
                elif lw.startswith("-"):
                    i += 1
                elif pos_path is None:
                    pos_path = w
                    i += 1
                else:
                    i += 1   # trailing positional values (e.g. Set-Content path "content") are content, not paths
            if pos_path:
                targets.append(_join_cd(base_dir, pos_path))
        elif cmd in _PATH_MUTATION_CMDS:
            i = 1
            while i < len(raw_toks):
                w, _q = raw_toks[i]
                lw = w.lower()
                if lw in _SHELL_PATH_FLAGS and i + 1 < len(raw_toks):
                    targets.append(_join_cd(base_dir, raw_toks[i + 1][0]))
                    i += 2
                elif lw in _SHELL_VALUE_FLAGS and i + 1 < len(raw_toks):
                    i += 2
                elif lw.startswith("-"):
                    i += 1
                else:
                    targets.append(_join_cd(base_dir, w))
                    i += 1
        elif cmd == "git" and len(raw_toks) >= 3:
            sub = raw_toks[1][0].lower()
            rest = [w for w, _ in raw_toks[2:]]
            if sub == "restore":
                for w in rest:
                    if w != "--" and not w.startswith("-"):
                        targets.append(_join_cd(base_dir, w))
            elif sub == "checkout" and "--" in rest:
                idx = rest.index("--")
                for w in rest[idx + 1:]:
                    if w and not w.startswith("-"):
                        targets.append(_join_cd(base_dir, w))
        elif cmd in _INTERPRETER_CMDS and any(k in seg for k in ("open(", "write_text", "write_bytes", "WriteAll", "writeFile")):
            for pm in _INLINE_WRITE_RE.finditer(seg):
                targets.append(_join_cd(base_dir, pm.group(1)))
    return targets


def _track_hook_tokens(
    data: dict,
    sid: str,
    active: str | None,
    saved_state: dict,
    task_info: dict,
    tool_input: dict | None = None,
) -> int | None:
    """Track cumulative token usage for active bounded tasks in session state without modifying task.sig."""
    candidates: list[int] = []
    raw_task = task_info.get("tokens_used")
    if isinstance(raw_task, int) and not isinstance(raw_task, bool) and raw_task >= 0:
        candidates.append(raw_task)
    usage = data.get("usage")
    usage_dict = usage if isinstance(usage, dict) else {}
    for raw in (usage_dict.get("total_tokens"), data.get("tokens_used")):
        if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0:
            candidates.append(raw)
    tpath = data.get("transcriptPath") or data.get("transcript_path")
    if isinstance(tpath, str) and tpath.strip():
        tp = Path(tpath)
        if tp.is_file():
            try:
                candidates.append(max(1, min(tp.stat().st_size, 5_000_000) // 4))
            except OSError:
                pass
    prev = 0
    if sid and saved_state.get("task_id") == active and isinstance(saved_state.get("tokens_used"), int):
        prev = saved_state["tokens_used"]
    delta = 0
    if tool_input:
        delta = max(1, len(json.dumps(tool_input, ensure_ascii=False)) // 4)
    elif data.get("prompt"):
        delta = max(1, len(str(data.get("prompt", ""))) // 4)
    total = max([prev + delta, *candidates]) if (prev or delta or candidates) else None
    if total is not None and sid:
        updated = dict(saved_state)
        if active:
            updated["task_id"] = active
        updated["tokens_used"] = total
        set_session_state(sid, **updated)
    return total


def _normalize_hook_event(data: dict, project):
    """Normalize agent protocols before applying the shared event policy."""
    agy = bool("conversationId" in data or "toolCall" in data or "invocationNum" in data
               or "terminationReason" in data or "executionNum" in data)
    if agy:
        agy_data = _agy_event(data)
        if agy_data is None:
            return None
        data = agy_data
        if data["cwd"]:   # agy runs hooks in the folder of hooks.json, not the project
            project = Project(Path(data["cwd"]).resolve(), project.agent_name)
    event = data.get("hook_event_name") or data.get("event") or "UserPromptSubmit"
    kimi = bool(project.agent_name == "kimi" or os.environ.get("AUTOHARNESS_AGENT") == "kimi"
                or ("event" in data and "hook_event_name" not in data and not agy))

    return data, project, event, agy, kimi


def _hook_user_prompt(data, project, catalog, sid, state, active, saved_state, foreign, *, agy, kimi):
    """Record the user's prompt and emit the agent's context response."""
    if foreign and state != "waived" and saved_state.get("told") != active:
        ctx = handoff(Task(project, active), sid)
        set_session_state(sid, state="pending", task_id=active, via="other session", told=active)
        if kimi:
            sys.stdout.write(ctx + "\n")
            return 0
        out({"injectSteps": [{"ephemeralMessage": ctx}]} if agy else
            {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}})
        return 0
    if active and not foreign and state != "waived":
        try:
            lessons.note_user_message(Task(project, active), str(data.get("prompt", "")),
                                      started_by=saved_state.get("prompt"))
        except OSError:
            pass   # a lost note must never block the user's message
    if active:
        return 0
    # with no task open, the latest message is the one that sets the next task, also after a task ended or
    # was waived: init reads it, and an older one would raise a chore to full for what that one asked
    if sid:
        next_prompt = {k: v for k, v in saved_state.items()
                       if k not in ("task_id", "input_reminder", "tokens_used", "stop_seen")}
        set_session_state(sid, **(next_prompt | {"prompt": data.get("prompt", "")[:PROMPT_KEPT]}))
    if state in ("done", "waived"):
        return 0
    if catalog is None:
        catalog = Catalog.load()
    ctx = hook_context(catalog, data.get("prompt", ""), sid) or ""
    if not ctx:
        return 0
    if sid:
        set_session_state(sid, state="pending", prompt=data.get("prompt", "")[:PROMPT_KEPT])
    if kimi:
        sys.stdout.write(ctx + "\n")
        return 0
    if agy:
        ctx = ("This is Antigravity CLI (agy). Use ~/.gemini/config/skills/autoharness/SKILL.md "
               "and `autoharness --agent agy init` with the exact request, including every constraint. "
               "If another skills directory suggests --agent gemini, use agy for this session. "
               "Follow brief_checklist. Skip web research for local preparation. Otherwise use built-in search before the brief. Defer shell downloads until after the brief. "
               "In PowerShell put complex checks in a test file and use autoharness verify run with its path "
               "instead of nesting quoted commands. Follow review_policy after self-review. "
               "When the task requires a reference, inspect the original before deciding details. "
               "Check that it covers all requested entities and relationships. Record reference and facts "
               "before implementation. Test components separately. Read the actual verdict of a running "
               "critic, resolve major findings and recheck the newest result before teardown. " + ctx)
    out({"injectSteps": [{"ephemeralMessage": ctx}]} if agy else
        {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}})
    return 0


def _chain_example(tool: str, foreign: bool) -> str:
    shell = tool if tool in ("Bash", "PowerShell") else "Bash"
    for cmd in ("autoharness status; git status", "autoharness status"):
        if _is_autoharness_call(shell, {"command": cmd}, allow_reads=not foreign):
            return cmd
    return ""


def _hook_pre_tool(data, project, sid, state, active, saved_state, task_info, foreign, *, agy, kimi):
    """Apply shared pre-tool gating and encode denials for the calling agent."""
    def _deny(reason: str) -> int:
        if kimi:
            sys.stderr.write(reason + "\n")
            return 2
        out({"decision": "deny", "reason": reason} if agy else
            {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                    "permissionDecisionReason": reason}})
        return 0
    tool, tool_input = data.get("tool_name", ""), data.get("tool_input") or {}
    if kimi and tool in KIMI_TOOLS:
        tool = KIMI_TOOLS[tool]
    if sid and state != "waived" and (times := _repeated(sid, tool, tool_input)) > REPEAT_LIMIT:
        reason = (f"This is the same {tool} call, unchanged, for the {times}th time in a row: repeating it "
                  "will not give a different result. Change what you call (the command, its input, the "
                  "approach); if a tool, input or know-how is missing, `autoharness need <capability> "
                  "--reason \"<what blocks you>\"`; or stop and ask the user.")
        return _deny(reason)
    # the key is never for tools, even in a call that looks like reading autoharness's own files
    if (key_reason := _writes_records(tool, tool_input, project.root)) == KEY_DENIED:
        return _deny(key_reason)
    if _is_autoharness_call(tool, tool_input, allow_reads=not foreign or state == "waived"):
        if foreign and state != "waived" and _autoharness_subcommand(tool, tool_input) in ("init", "teardown"):
            reason = handoff(Task(project, active), sid)
            return _deny(reason)
        if (active and not foreign and state != "waived"
                and _autoharness_subcommand(tool, tool_input) == "teardown"
                and (flags := _user_flags(tool, tool_input))
                and not lessons.user_messages(Task(project, active))):
            reason = (f"`teardown {' / '.join(flags)}` ends the task on the user's word, and the user has "
                      "said nothing since this task started: you cannot accept your own result for them. "
                      "Finish what teardown asks for (its `problems`), or stop and ask the user whether "
                      "they accept the result as it is; pass their words only after they answer.")
            return _deny(reason)
        # a full task ended before its brief is dropped, and starting it again lighter escapes the brief
        elif (active and not foreign and state != "waived"
                and _autoharness_subcommand(tool, tool_input) == "teardown"
                and not {"-h", "--help"} & set(_autoharness_words(tool, tool_input))
                and (info := Task(project, active).info()).get("mode", "full") != "light"
                and not info.get("brief") and not lessons.user_messages(Task(project, active))):
            reason = ("This task has no brief yet, and ending it now drops it: only the user decides that. "
                      "If the brief is refused, do what its error says (quote the user's constraints or "
                      "`none`; search for each area and take or create a skill). If you think the task "
                      "needs no harness, stop and ask the user; `autoharness waive` takes their words.")
            return _deny(reason)
        return 0  # the skill and its CLI always pass; only a recorded brief opens the gate
    if active and not foreign and task_info.get("risk", {}).get("enforce") and state != "waived":
        from autoharness.scope import required_upgrade
        targets = None
        if EDIT_TOOLS.match(tool):
            targets = _path_values(tool_input)
        elif tool in ("Bash", "PowerShell") and not _is_readonly_shell_call(tool, tool_input):
            targets = _extract_shell_write_targets(str(tool_input.get("command", "")), bash=tool == "Bash")
        if targets is not None and (level := required_upgrade(task_info, targets)):
            return _deny(f"Scope changed. Run `autoharness mode {level}` before this operation.")
    if write_reason := _writes_records(tool, tool_input, project.root):
        return _deny(write_reason)
    if (state == "done" and active and not foreign and GATED_TOOLS.match(tool)
            and (brief_bounds := (task_info.get("brief") or {}).get("bounds"))):
        from autoharness import consequence
        if EDIT_TOOLS.match(tool):
            bound_targets = _path_values(tool_input)
        elif tool in ("Bash", "PowerShell"):
            bound_targets = _extract_shell_write_targets(str(tool_input.get("command", "")), bash=tool == "Bash")
        else:
            bound_targets = []
        action_desc = (
            f"{tool} {tool_input.get('command', '')}".strip()
            if tool in ("Bash", "PowerShell")
            else tool
        )
        tokens_used = _track_hook_tokens(data, sid, active, saved_state, task_info, tool_input=tool_input)
        checks: list[str | None] = list(bound_targets) if bound_targets else [None]
        for b_target in checks:
            bres = consequence.check_autonomy_bounds(
                project.root,
                target=b_target,
                bounds=brief_bounds,
                tokens_used=tokens_used,
                action_type=action_desc,
            )
            if not bres.get("within_bounds", True):
                return _deny("Bounded autonomy limit: " + "; ".join(bres.get("violations", [])))
    if _is_recovery_call(tool, tool_input):
        if (active and not foreign and (brief_bounds := (task_info.get("brief") or {}).get("bounds"))
                and tool in ("Bash", "PowerShell")):
            rec_targets = _extract_shell_write_targets(str(tool_input.get("command", "")), bash=tool == "Bash")
            if rec_targets:
                from autoharness import consequence
                for b_target in rec_targets:
                    bres = consequence.check_autonomy_bounds(project.root, target=b_target, bounds=brief_bounds)
                    if not bres.get("within_bounds", True):
                        return _deny("Bounded autonomy limit: " + "; ".join(bres.get("violations", [])))
        return 0
    server_name = None
    if (server := MCP_TOOL.match(tool)) and server[1] != GATEWAY_NAME:
        server_name = server[1]
    elif tool == "call_mcp_tool" and isinstance(tool_input, dict) and tool_input.get("ServerName"):
        server_name = tool_input["ServerName"]
    elif tool.startswith("mcp_") and not tool.startswith("mcp__"):
        parts = tool.split("_")
        if len(parts) >= 3:
            server_name = parts[1]
    if active and not foreign and server_name and server_name != GATEWAY_NAME:
        from autoharness.gateway import note_call
        note_call(project.root, server_name)   # the gateway counts its own servers' calls
    if (state == "done" and active and not foreign and task_info.get("mode", "full") != "light"
            and task_info.get("brief") and GATED_TOOLS.match(tool) and not MCP_TOOL.match(tool)):
        if (missing := cli_ref("_skills_not_installed", _skills_not_installed)(
                project, Task(project, active), templates=False)):
            reason = ("Install what the brief covers its areas with before doing the work, so the work is done "
                      "with it, not around it: " + "; ".join(missing) + ". Run each install in a separate tool call. Reading files stays open.")
            return _deny(reason)
        # Acquisition and extraction may themselves require writing a helper.
        # Interrupt once per task, then leave those preparatory edits available.
        if (sid and EDIT_TOOLS.match(tool) and saved_state.get("input_reminder") != active
                and not any(e["kind"] == "reference" for e in task_info.get("evidence", []))
                and (input_reason := evidence.needs_facts(Catalog.load(), Task(project, active)))):
            set_session_state(sid, **(session_state(sid) | {"input_reminder": active}))
            return _deny(input_reason + ". Inspect the original and register it before implementation. "
                         "If this edit prepares the input itself, retry it now.")
    if (state == "done" and active and not foreign and EDIT_TOOLS.match(tool)
            and (edit_reason := _unchecked_edits(sid, active, task_info))):
        return _deny(edit_reason)
    if state == "pending" and GATED_TOOLS.match(tool):
        if not foreign and _is_readonly_shell_call(tool, tool_input):
            return 0
        if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            paths = [Path(v) for v in _path_values(tool_input)]
            if paths and all(_is_args_file(p) or _is_openspec_file(p) for p in paths):
                return 0
        reason = handoff(Task(project, active), sid) if foreign else (
            "autoharness first: invoke the `autoharness` skill, run `autoharness init`, review the skills and "
            "MCP servers it discovers, and record `autoharness brief ...` before using " + tool + ". "
            f"Example: `{_chain_example(tool, foreign)}`. Use one autoharness invocation with optional cd and safe reads separated by ;, && or newlines, "
            "and at the end `2>&1` and read-only filters (`| head`, `| tail`, `| jq`, `| grep`, "
            "`| Select-Object -First N`, `| Out-String`, `| ConvertFrom-Json`); outside quotes no other "
            "`;`, `|`, `&&`, `#`, redirection or brackets; `$(...)` and backticks only inside single "
            "quotes; `\\\"` only in Bash. Long texts go in on stdin: `autoharness brief --args-file - "
            "<<'EOF'` + JSON + `EOF` in Bash, or `@'` + JSON + `'@ | autoharness brief --args-file -` in "
            "PowerShell. "
            "Reading files is still allowed. If the user explicitly said not to use it, run "
            f"`autoharness waive {sid} --reason \"<their words>\"` and tell the user.")
        return _deny(reason)
    return 0


def cmd_hook(args, project, catalog=None):
    """Claude Code hook for UserPromptSubmit, PreToolUse and Stop: make every real task go through autoharness.
    Antigravity CLI calls it for PreInvocation, PreToolUse and Stop, translated by `_agy_event`.

    The first substantial prompt of a session puts it in `pending`; tools that do work are denied until the
    agent invokes the skill, starts a task, or the user waives it. Writes to the task records are denied
    always (`_writes_records`), and ending a turn with the session's task still open is sent back once
    (`_stop_gate`). Must never break the session, so any
    internal failure lets the call through (for agy too: it reads empty output as no decision, `{}` as deny).
    """
    try:
        normalized = _normalize_hook_event(json.loads(_read_stdin_utf8() or "{}"), project)
        if normalized is None:
            return 0
        data, project, event, agy, kimi = normalized

        sid = str(data.get("session_id") or data.get("thread_id") or "")
        saved_state = session_state(sid) if sid else {}
        state = saved_state.get("state")
        active = project.active_id()
        task_info = Task(project, active).info() if active else {}
        reviewer = task_info.get("answer_ids", {}).get(os.environ.get(reviewers.ENV_FLAG, ""), {})
        if reviewer and not reviewer.get("used") and not reviewer.get("retired"):
            return 0   # the reviewer `critic --run` started for its pending prompt: read-only, no task of its own
        if active and sid and sid != task_info.get("owner"):
            # a subagent the author gave a pending prompt to: it reviews the task, it does not own or take it
            if saved_state.get("state") == "reviewer" and saved_state.get("reviews") in _pending_answers(task_info):
                return 0
            told = str(data.get("prompt", "")) if event == "UserPromptSubmit" else ""
            if not told and data.get("transcriptPath"):
                told = _agy_prompt(data.get("transcriptPath"))
            if told and (reviews := _reviewer_prompt(told, active, task_info)):
                set_session_state(sid, state="reviewer", reviews=reviews, prompt=told[:PROMPT_KEPT])
                return 0
        is_reviewer = bool(active and sid and sid != task_info.get("owner")
                           and saved_state.get("state") == "reviewer"
                           and saved_state.get("reviews") in _pending_answers(task_info))
        if is_reviewer:
            return 0
        owner = task_info.get("owner")
        # the task belongs to another session: this one is told about it and stays gated until it claims it
        foreign = bool(active and sid and owner and owner != sid and task_info.get("status") == "active")
        # a task its owner left alone that long no longer holds other sessions' tools, only its own commands
        abandoned = foreign and idle_hours(Task(project, active)) >= STALE_HOURS
        if active and sid and state != "waived":
            ready = task_info.get("mode") == "light" or bool(task_info.get("brief"))
            wanted = "free" if abandoned else "pending" if foreign or not ready else "done"
            via = ("abandoned" if abandoned else "other session" if foreign else
                   "light" if task_info.get("mode") == "light" else
                   "brief" if ready else "waiting")
            if state != wanted or saved_state.get("task_id") != active or saved_state.get("via", via) != via:
                prev_tok = saved_state.get("tokens_used") if saved_state.get("task_id") == active else None
                next_state = {"state": wanted, "task_id": active, "via": via, "told": saved_state.get("told"),
                              "stop_seen": saved_state.get("stop_seen"), "prompt": saved_state.get("prompt")}
                if isinstance(prev_tok, int):
                    next_state["tokens_used"] = prev_tok
                set_session_state(sid, **next_state)
                saved_state = next_state
                state = wanted
        if event == "Stop":
            return _stop_gate(data, sid, state, active, task_info, project=project, agy=agy, kimi=kimi)
        if event == "UserPromptSubmit":
            return _hook_user_prompt(data, project, catalog, sid, state, active, saved_state, foreign,
                                     agy=agy, kimi=kimi)
        if event == "PreToolUse":
            return _hook_pre_tool(data, project, sid, state, active, saved_state, task_info, foreign,
                                  agy=agy, kimi=kimi)
        return 0
    except Exception:  # noqa: BLE001 - a hook must not break the session
        return 0


def _reviewer_can_start(agent: str) -> bool:
    """Whether autoharness can start a fresh reviewer of this agent kind here (`--run`)."""
    if agent in ("cursor", "agent"):
        return bool(shutil.which("agent") or shutil.which("cursor"))
    return agent in reviewers.AGENTS and bool(shutil.which(agent))


def _pending_answers(info: dict) -> list[str]:
    """Answer ids of the task's prompts still waiting for their answer, the latest first."""
    ids = info.get("answer_ids", {})
    return sorted((i for i, a in ids.items() if not a.get("used") and not a.get("retired")),
                  key=lambda i: ids[i].get("issued", ""), reverse=True)


def _reviewer_prompt(text: str, task_id: str, info: dict) -> str | None:
    """The pending answer id a session's first prompt hands it (the id itself, or the task's prompt file), or None."""
    pending = _pending_answers(info)
    named = next((i for i in pending if i in text), None)
    if named or not pending:
        return named
    return pending[0] if re.search(rf"tasks[\\/]+{re.escape(task_id)}[\\/]+prompts[\\/]", text) else None


REPEAT_LIMIT = 5   # the same call this many times in a row may pass; one more is a loop, not progress
EDIT_TOOLS = re.compile(r"^(Write|Edit|MultiEdit|NotebookEdit)$")
MCP_TOOL = re.compile(r"^mcp__(.+?)__")
# file edits after a review that found blocking problems, before an independent critic must see the work again:
# an author fixing alone grades its own fixes, and in the end grades them "none"
EDITS_BEFORE_CRITIC = 20


def _unchecked_edits(sid: str, task_id: str, info: dict) -> str | None:
    """Why this edit is denied when the author has edited the work EDITS_BEFORE_CRITIC times without a critic
    seeing it: after the first result, before any critic, or after a review that found blocking problems; None
    otherwise. Counted per session and reset by each critic review."""
    reviews = info.get("reviews", [])
    critics = sum(1 for r in reviews if r["by"] == "critic")
    if any(a["kind"] == "critic" and not a.get("used") and not a.get("retired")
           for a in info.get("answer_ids", {}).values()):
        return None  # a critic prompt is out: its answer has to be saved to a file to be recorded
    first = not critics and any(e["kind"] == "result" for e in info.get("evidence", []))
    if not sid or not (first or reviews and reviews[-1]["worst"] in evidence.BLOCKING):
        return None
    counter = session_file(sid).with_suffix(".edits.json")
    try:
        seen = json.loads(counter.read_text("utf-8"))
    except (OSError, ValueError):
        seen = {}
    if seen.get("task") != task_id or seen.get("critics") != critics:
        seen = {"task": task_id, "critics": critics, "edits": 0}
    seen["edits"] += 1
    try:
        counter.parent.mkdir(parents=True, exist_ok=True)
        counter.write_text(json.dumps(seen), "utf-8")
    except OSError:
        return None
    if seen["edits"] <= EDITS_BEFORE_CRITIC:
        return None
    since = "the first result" if first else "a review found blocking problems"
    return (f"{seen['edits'] - 1} edits since {since}, and no independent critic has seen "
            "the work since: you are grading your own fixes. Record the current result (`autoharness evidence add "
            "<file> --kind result`, or `autoharness evidence diff` for code), run `autoharness critic` and record its "
            "answer; editing opens again with that review.")


def _repeated(sid: str, tool: str, tool_input: dict) -> int:
    """How many times in a row this session has now made exactly this call (this one included)."""
    key = hashlib.sha256(json.dumps([tool, tool_input], sort_keys=True, ensure_ascii=False, default=str)
                         .encode("utf-8")).hexdigest()[:16]
    calls = session_file(sid).with_suffix(".calls.json")
    try:
        last = json.loads(calls.read_text("utf-8"))
    except (OSError, ValueError):
        last = {}
    count = last.get("count", 0) + 1 if last.get("key") == key else 1
    try:
        calls.parent.mkdir(parents=True, exist_ok=True)
        calls.write_text(json.dumps({"key": key, "count": count}), "utf-8")
    except OSError:
        pass
    return count


def _stop_gate(data: dict, sid: str, state: str | None, active: str | None, task_info: dict,
               project: Project | None = None, agy: bool = False, kimi: bool = False) -> int:
    """Claude Code's, Antigravity's and Kimi Code's Stop event: the agent is ending its turn while its own task is still open.
    Once per state of the task it is sent back to finish (verify, critic, teardown) or to say it is waiting on the user;
    a second stop with nothing changed goes through, so a turn that must end (a question, an approval) still can."""
    if data.get("stop_hook_active") or not (active and sid) or state == "waived":
        return 0
    if task_info.get("status") != "active":
        return 0
    owner = task_info.get("owner")
    if owner and owner != sid:
        return 0
    if not owner and project and idle_hours(Task(project, active)) >= STALE_HOURS:
        return 0
    saved = session_state(sid)
    user_prompt = str(saved.get("prompt") or "").strip().lower()
    # Conversational or pause signals from the user: do not block dialogue turns
    if any(w in user_prompt for w in ("стоп", "stop", "пауза", "pause", "подожди", "wait", "?", "что скажешь", "как думаешь", "почему", "зачем", "как")):
        return 0
    # If the task's latest state/review explicitly tells the agent to ask or wait for the user
    reviews = task_info.get("reviews", [])
    if reviews and any(phrase in str(reviews[-1]).lower() for phrase in ("ask the user", "before they answer")):
        return 0
    mark = hashlib.sha256(json.dumps(task_info, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    if saved.get("stop_seen") == mark:
        return 0
    set_session_state(sid, **(saved | {"stop_seen": mark}))
    left = []
    if task_info.get("mode") != "light" and not task_info.get("brief"):
        left.append("record the brief")
    if not task_info.get("runs") and not task_info.get("checks"):
        left.append("check the result (`autoharness verify run \"<command>\"`)")
    if reviews and reviews[-1].get("worst") in ("major", "blocker"):
        left.append("inspect the last review in `autoharness status`, resolve its findings and run "
                    "a fresh critic on the updated result. Wait for the verdict before reporting completion")
    left.append("`autoharness teardown`")
    reason = (f"autoharness task {active} is still open: {task_info.get('task', '')[:200]!r}. Before you end "
              f"the turn: {'; '.join(left)} (teardown says what else it owes, such as a critic). If you are "
              "stopping on purpose (a question for the user, an approval, an accepted result), say so in your "
              "reply and end the turn again: this reminder comes once per state of the task.")
    if kimi:
        sys.stderr.write(reason + "\n")
        return 2
    decision = "continue" if agy else "block"
    out({"decision": decision, "reason": reason})
    return 0


def cmd_waive(args, project, catalog):
    set_session_state(args.session_id, state="waived", reason=args.reason)
    log = recipes.home() / "waivers.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "session": args.session_id,
                            "project": str(project.root), "reason": args.reason}, ensure_ascii=False) + "\n")
    out({"status": "waived", "session": args.session_id,
         "next": "Tell the user autoharness was skipped for this session, and why."})
    return 0


def _our_hook_command(command: str) -> bool:
    return command == HOOK_COMMAND or command.endswith("-m autoharness hook")


def hook_command() -> str:
    """How an agent should start the hook.

    On Windows the `autoharness` command is a uv launcher exe. Anything that starts it through
    cmd.exe (agy, Claude Code, Kimi, ZCode) can see that launcher exit 1 with an empty stderr
    before Python runs, and then refuse every tool. Calling the interpreter with `-m` skips it.
    """
    if os.name != "nt":
        return HOOK_COMMAND
    # Forward slashes: hooks run through a shell (bash in Claude Code on Windows), where a
    # backslash is an escape character and `C:\Users\...` becomes `C:Users...`.
    exe = Path(sys.executable).resolve().as_posix()
    if any(ch in exe for ch in ' \t"&<>()@^|'):
        exe = '"' + exe.replace('"', '""') + '"'
    return f"{exe} -m autoharness hook"


CODEX_HOOK_TIMEOUT = 3


def _hook_handler(matcher: str | None = None, *, timeout: int = 10) -> dict:
    entry: dict[str, Any] = {"hooks": [{"type": "command", "command": hook_command(), "timeout": timeout}]}
    if matcher:
        entry = {"matcher": matcher, **entry}
    return entry


def install_hook(settings: Path, remove: bool = False, *, timeout: int = 10) -> str:
    """Add or remove the autoharness hooks in a Claude Code settings file or Codex hooks.json, keeping everything else."""
    data = json.loads(settings.read_text("utf-8-sig")) if settings.exists() else {}
    hooks = data.setdefault("hooks", {})
    ours = lambda h: _our_hook_command(h.get("command") or "")  # noqa: E731
    wanted = {"UserPromptSubmit": None, "PreToolUse": PRE_TOOL_MATCHER, "Stop": None}
    changed = False
    for event, matcher in wanted.items():
        entries = hooks.setdefault(event, [])
        mine = [e for e in entries if any(ours(h) for h in e.get("hooks", []))]
        stale = any(
            h.get("command") != hook_command() or h.get("timeout") != timeout
            for e in mine
            for h in e.get("hooks", [])
            if ours(h)
        )
        if remove or (mine and mine[0].get("matcher") != matcher) or stale:
            for e in mine:
                e["hooks"] = [h for h in e["hooks"] if not ours(h)]
            hooks[event] = entries = [e for e in entries if e.get("hooks")]
            changed = changed or bool(mine)
            mine = []
        if not remove and not mine:
            entries.append(_hook_handler(matcher, timeout=timeout))
            changed = True
        if not hooks[event]:
            del hooks[event]
    if not changed:
        return "not_installed" if remove else "already_installed"
    transactions.atomic_write(settings, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return "removed" if remove else "installed"


def install_codex_hook(hooks_file: Path, remove: bool = False) -> str:
    """Add or remove the autoharness hooks in OpenAI Codex CLI hooks.json (3s timeout limit)."""
    return install_hook(hooks_file, remove=remove, timeout=CODEX_HOOK_TIMEOUT)


def agy_hook_command() -> str:
    """Same Windows-safe hook command every agent installer writes."""
    return hook_command()


def install_agy_hook(hooks_file: Path, remove: bool = False) -> str:
    """Add or remove the `autoharness` entry of an Antigravity CLI hooks.json, keeping everything else."""
    data = json.loads(hooks_file.read_text("utf-8-sig")) if hooks_file.exists() else {}
    handler = {"type": "command", "command": hook_command(), "timeout": 10}
    wanted = {
        "PreInvocation": [handler],
        "PreToolUse": [{"matcher": AGY_PRE_TOOL_MATCHER, "hooks": [handler]}],
        "Stop": [handler],
    }
    if remove:
        if data.pop("autoharness", None) is None:
            return "not_installed"
    elif data.get("autoharness") == wanted:
        return "already_installed"
    else:
        data["autoharness"] = wanted
    transactions.atomic_write(hooks_file, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return "removed" if remove else "installed"


def _toml_basic(value: str) -> str:
    """A TOML basic string. Windows paths must escape `\\` or `\\U` becomes a unicode escape."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _kimi_hook_block() -> str:
    command = _toml_basic(hook_command())
    return (
        "# >>> autoharness:hooks\n"
        "[[hooks]]\n"
        'event = "UserPromptSubmit"\n'
        f"command = {command}\n"
        "\n"
        "[[hooks]]\n"
        'event = "PreToolUse"\n'
        f'matcher = "{KIMI_PRE_TOOL_MATCHER}"\n'
        f"command = {command}\n"
        "\n"
        "[[hooks]]\n"
        'event = "Stop"\n'
        f"command = {command}\n"
        "# <<< autoharness:hooks\n"
    )
KIMI_HOOK_BLOCK_RE = re.compile(r"^# >>> autoharness:hooks\n.*?^# <<< autoharness:hooks\n?", re.M | re.S)


def install_kimi_hook(config_file: Path, remove: bool = False) -> str:
    """Add or remove the autoharness [[hooks]] in a Kimi Code config.toml, keeping everything else."""
    text = config_file.read_text("utf-8") if config_file.exists() else ""
    if text:
        try:
            tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise HarnessError(f"{config_file} is not valid TOML ({e}); not changing it") from e

    has_block = bool(KIMI_HOOK_BLOCK_RE.search(text))
    if remove:
        if not has_block:
            if text and (HOOK_COMMAND in text or "-m autoharness hook" in text):
                text = re.sub(r"\[\[hooks\]\][^\[]*?command\s*=\s*\"[^\"]*autoharness hook\"[^\[]*?\n?", "", text, flags=re.S)
                agents._write_text(config_file, text)
                return "removed"
            return "not_installed"
        new_text = KIMI_HOOK_BLOCK_RE.sub("", text)
        agents._write_text(config_file, new_text)
        return "removed"

    block = _kimi_hook_block()
    if has_block:
        m = KIMI_HOOK_BLOCK_RE.search(text)
        if m and m.group(0).strip() == block.strip():
            return "already_installed"
        new_text = KIMI_HOOK_BLOCK_RE.sub(lambda _match: block, text)
    else:
        sep = "\n" if text and not text.endswith("\n") else ""
        gap = "\n" if text.strip() else ""
        new_text = text + sep + gap + block

    try:
        tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as e:
        raise HarnessError(f"generated TOML is invalid ({e})") from e

    agents._write_text(config_file, new_text)
    return "installed"


def install_zcode_hook(settings: Path, remove: bool = False) -> str:
    """Add or remove autoharness hooks in ZCode setting.json or .zcode/config.json."""
    if settings.exists():
        raw = settings.read_text("utf-8-sig")
        try:
            data = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as e:
            raise HarnessError(f"{settings} is not valid JSON ({e})") from e
        if data is None:
            data = {}
        elif not isinstance(data, dict):
            raise HarnessError(f"{settings} root JSON must be an object")
    else:
        data = {}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        hooks = {}
        data["hooks"] = hooks
    ours = lambda h: isinstance(h, dict) and _our_hook_command(h.get("command") or "")  # noqa: E731
    wanted = {"UserPromptSubmit": None, "PreToolUse": PRE_TOOL_MATCHER, "Stop": None}
    changed = False
    if "events" in hooks:
        if not isinstance(hooks["events"], dict):
            hooks["events"] = {}
        target = hooks["events"]
    else:
        target = hooks
    if not remove and hooks.get("enabled") is not True:
        hooks["enabled"] = True
        changed = True
    for event, matcher in wanted.items():
        entries = target.get(event)
        if not isinstance(entries, list):
            entries = []
            target[event] = entries
        mine = [e for e in entries if isinstance(e, dict) and isinstance(e.get("hooks"), list)
                and any(ours(h) for h in e["hooks"])]
        stale = any(h.get("command") != hook_command() for e in mine for h in e.get("hooks", []) if ours(h))
        if remove or stale:
            for item in mine:
                item["hooks"] = [h for h in item["hooks"] if not ours(h)]
            target[event] = entries = [item for item in entries if isinstance(item, dict) and item.get("hooks")]
            changed = changed or bool(mine)
            mine = []
        if not remove and not mine:
            entries.append(_hook_handler(matcher))
            changed = True
    if not changed:
        return "not_installed" if remove else "already_installed"
    if remove:
        has_other_hooks = any(isinstance(v, list) and bool(v) for k, v in target.items() if k != "enabled")
        if not has_other_hooks:
            hooks["enabled"] = False
    transactions.atomic_write(settings, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return "removed" if remove else "installed"


def cmd_install_hook(args, project, catalog):
    if project.agent.name == "zcode":
        if args.settings:
            settings = Path(args.settings)
        elif args.user:
            settings = Path.home() / ".zcode" / "cli" / "setting.json"
        else:
            settings = project.root / ".zcode" / "config.json"
        status = install_zcode_hook(settings, remove=args.remove)
        out({"status": status, "settings": str(settings), "command": hook_command(),
             "next": "Takes effect in new ZCode sessions: restart ZCode."})
        return 0
    if project.agent.name == "kimi" or (args.settings and Path(args.settings).suffix == ".toml"):
        if args.settings:
            settings = Path(args.settings)
        else:
            kimi_home = Path(os.environ["KIMI_CODE_HOME"]) if os.environ.get("KIMI_CODE_HOME") else Path.home() / ".kimi-code"
            settings = kimi_home / "config.toml"
        status = install_kimi_hook(settings, remove=args.remove)
        out({"status": status, "settings": str(settings), "command": hook_command(),
             "next": "Takes effect in new Kimi Code sessions: restart Kimi Code."})
        return 0
    if project.agent.name == "agy":
        if args.settings:
            settings = Path(args.settings)
        elif args.user:
            settings = Path.home() / ".gemini" / "config" / "hooks.json"
        else:
            settings = project.root / ".agents" / "hooks.json"
        status = install_agy_hook(settings, remove=args.remove)
        out({"status": status, "settings": str(settings), "command": hook_command(),
             "next": "Takes effect in new agy sessions: restart agy (a project hooks.json loads once the folder is trusted)."})
        return 0
    if project.agent.name == "codex":
        if args.settings:
            settings = Path(args.settings)
        elif args.user:
            settings = Path.home() / ".codex" / "hooks.json"
        else:
            settings = project.root / ".codex" / "hooks.json"
        status = install_codex_hook(settings, remove=args.remove)
        out({"status": status, "settings": str(settings), "command": hook_command(),
             "next": "Takes effect in new Codex sessions (trust hooks in Codex /hooks if prompted; project .codex/hooks.json loads once trusted)."})
        return 0
    if args.settings:
        settings = Path(args.settings)
    elif args.user:
        settings = Path.home() / ".claude" / "settings.json"
    else:
        settings = project.root / ".claude" / "settings.json"
    status = install_hook(settings, remove=args.remove)
    out({"status": status, "settings": str(settings), "command": hook_command(),
         "next": "Takes effect in new Claude Code sessions (or open /hooks once in a running one)."})
    return 0


def cmd_agents(args, project, catalog):
    detected = agents.detect()
    out({"detected": detected, "default": agents.DEFAULT_AGENT,
         "agents": {a.name: {"title": a.title, "mcp_config": a.mcp_file, "skills_dir": a.skills_dir,
                             "user_skills_dir": "~/" + a.user_skills_dir} for a in agents.AGENTS.values()}})
    return 0


__all__ = [name for name in globals() if not name.startswith("__")]

