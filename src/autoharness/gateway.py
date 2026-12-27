"""The autoharness gateway: one MCP server the agent registers once, which runs the servers
`autoharness add mcp` puts in .autoharness/gateway.json, so they work without restarting the agent.

Two fixed meta-tools (harness_tools, harness_call) work in every agent. Native `<server>__<tool>`
tools and notifications/tools/list_changed are offered too, for agents that handle them.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from autoharness import __version__, approvals, egress
from autoharness.circuit import CircuitBreakerOpenError, CircuitBreakerRegistry, LRUTtlCache
from autoharness.env import HarnessError
from autoharness.mcp_client import PROTOCOL_VERSIONS, McpError, make_client, withheld_env

INSTRUCTIONS = ("Servers added with `autoharness add mcp` appear here without a restart. In Code Mode, call "
                "harness_search to find typed TypeScript signatures, and harness_execute(code) to run JavaScript in "
                "a Node.js process with restricted permissions (not an OS sandbox). You can also call harness_tools to see raw schemas, "
                "harness_call(server, tool, arguments), or native <server>__<tool> tools directly.")
META_TOOLS = [
    {"name": "harness_tools",
     "description": "List the MCP servers autoharness added for this task: each server's status (running, or the "
                    "error that stopped it) and its tools with their input schemas and, where the client shows "
                    "them, their native <server>__<tool> names. Call it after `autoharness add mcp`, and when "
                    "harness_call reports an unknown server or tool. It lists only servers added through "
                    "autoharness, not other MCP servers the client already has.",
     "inputSchema": {"type": "object", "properties": {
         "server": {"type": "string", "description": "Only this server; omit to list all of them."}}}},
    {"name": "harness_call",
     "description": "Call one tool on an MCP server autoharness added and return that tool's own result unchanged. "
                    "Take `server` and `tool` from harness_tools and pass `arguments` that match the tool's input "
                    "schema. A server still starting is waited for up to 30 seconds and one whose process exited is "
                    "restarted once; an unknown server, a server that "
                    "could not start, or the tool's own failure comes back as an error result that names the "
                    "cause. Calling <server>__<tool> directly, where the client shows it, does the same.",
     "inputSchema": {"type": "object", "properties": {
         "server": {"type": "string", "description": "Server name as harness_tools lists it."},
         "tool": {"type": "string", "description": "Tool name on that server (not the <server>__<tool> name)."},
         "arguments": {"type": "object", "description": "The tool's arguments, per its input schema."}},
                     "required": ["server", "tool"]}},
    {"name": "harness_search",
     "description": "Search available MCP servers and tools in Code Mode. Returns compact TypeScript definitions "
                    "(.d.ts) describing matching tool signatures and types. Omit `query` or pass '*' to return all.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Search term matching server, tool name, or description."}}}},
    {"name": "harness_execute",
     "description": "Execute JavaScript code in a Node.js process with restricted permissions (not an OS sandbox), with RPC access to all added MCP "
                    "servers via the global `mcp` object (e.g. `await mcp.server.tool(args)`). Combines chains of "
                    "calls, loops, and data aggregation in a single step without context bloat or secret leakage.",
     "inputSchema": {"type": "object", "properties": {
         "code": {"type": "string", "description": "The JavaScript code to execute. Use `return ...` to return data."},
         "timeout": {"type": "number", "description": "Execution timeout in seconds (default: 30)."}},
                     "required": ["code"]}},
    {"name": "harness_history_search",
     "description": "Search across task execution logs (`runs`), reviewer answers (`reviews`), and events on disk "
                    "without loading entire log files into model context. Implements active context retrieval.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Search term matching log output, test names, or review findings."},
         "kind": {"type": "string", "enum": ["all", "runs", "reviews"], "description": "Category to search (default: 'all')."},
         "max_matches": {"type": "number", "description": "Maximum number of snippet matches (default: 5)."}},
                     "required": ["query"]}},
    {"name": "harness_memory_search",
     "description": "Hybrid BM25 & LEANN vector search across project memory (.autoharness/memory.db): past rulings, lessons, decisions, review verdicts, and swarm tasks with Reciprocal Rank Fusion (RRF).",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Search term to match against titles and content."},
         "kind": {"type": "string", "enum": ["all", "ruling", "lesson", "review", "followup", "swarm_task"], "description": "Filter by memory kind (default: 'all')."},
         "mode": {"type": "string", "enum": ["hybrid", "fts", "vector"], "description": "Search mode: 'hybrid' (BM25 + vector RRF), 'fts' (BM25 only), or 'vector' (cosine only). Default: 'hybrid'."},
         "limit": {"type": "integer", "description": "Maximum number of ranked results to return (default: 5)."}},
                     "required": ["query"]}},
    {"name": "harness_memory_reconcile",
     "description": "Dynamic Knowledge Reconciliation & Memory Drift Detection (Google Research Harness² model): verify persistent memory (.autoharness/memory.db) against workspace files, AST symbols, and conflicting lessons, optionally pruning orphaned references.",
     "inputSchema": {"type": "object", "properties": {
         "prune_orphans": {"type": "boolean", "description": "Whether to permanently prune orphaned memory items whose files or tasks no longer exist (default: false)."},
         "kind": {"type": "string", "enum": ["all", "ruling", "lesson", "review", "followup", "swarm_task"], "description": "Filter by memory kind (default: 'all')."},
         "raw_json": {"type": "boolean", "description": "Return raw JSON dictionary instead of formatted Markdown report (default: false)."}}}},
    {"name": "harness_codemap",
     "description": "Generate or search a compact multi-language AST Symbol Map (Python, JS, TS, Java classes, methods, functions, signatures, docstrings) for the codebase, reducing token count by 80-90% compared to reading full files.",
     "inputSchema": {"type": "object", "properties": {
         "path": {"type": "string", "description": "Relative file or directory path (default: project root)."},
         "query": {"type": "string", "description": "Optional symbol or function name search query."},
         "policy": {"type": "boolean", "description": "Check deterministic AST structural policies (dead private methods, silenced exceptions, unclosed files)."},
         "check_shims": {"type": "boolean", "description": "Detect fake agent shortcuts, stubs, and mock cheats (EMPTY_STUB_BODY, TRIVIAL_RETURN_STUB, NOT_IMPLEMENTED_STUB, TRIVIAL_ASSERTION_CHEAT)."},
         "arch": {"type": "boolean", "description": "Analyze architecture dependency graph, detect cycles, and check layer boundary violations without tokens."},
         "impact": {"type": "string", "description": "Symbol name to compute blast radius, callers, callees, and impacted tests."},
         "callers": {"type": "string", "description": "Symbol name to find all direct callers across the codebase."},
         "raw_json": {"type": "boolean", "description": "Whether to return raw JSON instead of indented outline."}}}},
    {"name": "harness_swarm_status",
     "description": "Inspect status and progress of multi-agent swarm plans in .autoharness/swarm. Omit plan_id to inspect the most recent plan.",
     "inputSchema": {"type": "object", "properties": {
         "plan_id": {"type": "string", "description": "Optional swarm plan ID or file path."}}}},
    {"name": "harness_slots",
     "description": "Inspect, export, diff, or probe 8-slot modular harness scaffolding (system_prompt, guardrails, memory, skills, tool_guidance, scripts, subagents, middleware) and Propose-Probe-Compose contrastive loop (Google Research Harness² model).",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["inspect", "export", "diff", "probe"], "description": "Action: inspect (default), export, diff, or probe."},
         "target": {"type": "string", "description": "Target slots JSON file path for diff action."},
         "k": {"type": "integer", "description": "Number of contrastive harness variants to probe (probe action, default: 2)."},
         "raw_json": {"type": "boolean", "description": "Whether to return raw JSON instead of formatted report."}}}},
    {"name": "harness_swarm_run",
     "description": "Execute a multi-agent DAG swarm workflow with concurrent worker pool, role isolation, and hard verification gates.",
     "inputSchema": {"type": "object", "properties": {
         "plan_id": {"type": "string", "description": "Swarm plan ID or path to execute (default: most recent plan)."},
         "parallel": {"type": "integer", "description": "Maximum concurrent tasks (default: 4)."}}}},
    {"name": "harness_swarm_verify",
     "description": "Verify multi-agent swarm DAG contracts, topological invariants, artifact existence, and role isolation barriers (Google Research Harness² model).",
     "inputSchema": {"type": "object", "properties": {
         "plan_id": {"type": "string", "description": "Optional swarm plan ID or file path to verify (defaults to latest active plan)."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON instead of Markdown report."}},
         "required": []}},
    {"name": "harness_swarm_leases",
     "description": "Inspect active Morrow Intent Leases and path resource locks across running Swarm DAG tasks.",
     "inputSchema": {"type": "object", "properties": {
         "plan_id": {"type": "string", "description": "Optional swarm plan ID filter."}}}},
    {"name": "harness_swarm_receipts",
     "description": "Verify and inspect Morrow Receipt-Gated Completion tokens and cryptographic artifact proofs for a Swarm DAG plan.",
     "inputSchema": {"type": "object", "properties": {
         "plan_id": {"type": "string", "description": "Optional swarm plan ID or file path (defaults to latest plan)."}}}},
    {"name": "harness_drive_status",
     "description": "Inspect continuous autonomy backlog queue and current self-driving session status.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "harness_drive_run",
     "description": "Trigger an autonomous self-driving loop run over open followups with regression rollback protection.",
     "inputSchema": {"type": "object", "properties": {
         "max_tasks": {"type": "integer", "description": "Maximum followups to resolve in this session (default: 3)."},
         "dry_run": {"type": "boolean", "description": "Whether to return planned tasks without modifying code."},
         "followup_id": {"type": "integer", "description": "Optional specific followup ID to execute."},
         "test_command": {"type": "string", "description": "Custom regression test command (e.g. pytest tests/test_drive.py)."}}}},
    {"name": "harness_update_check",
     "description": "Check if newer versions of AutoHarness are available on GitHub.",
     "inputSchema": {"type": "object", "properties": {
         "repo": {"type": "string", "description": "Optional GitHub repo coordinates (default: D-Shey/autoharness)."}}}},
    {"name": "harness_permissions_status",
     "description": "Check if agent YOLO / auto-approval mode is active globally or at the project level.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "harness_permissions_enable",
     "description": "Enable project-level auto-permissions / YOLO mode so tool calls and command execution are not blocked by manual confirmation prompts.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "harness_simulate_action",
     "description": "Simulate consequences, blast radius, reversibility tier (IRREVERSIBLE, HIGH_RISK, REVERSIBLE, READ_ONLY), and rollback guidance before executing an action or requesting approval (Hugging Face arXiv:2610.40753).",
     "inputSchema": {"type": "object", "properties": {
         "action_type": {"type": "string", "enum": ["command", "file_delete", "file_modify", "gateway_reconfig", "query"], "description": "Type of action to simulate."},
         "target": {"type": "string", "description": "Target file path, command string, or MCP server name."},
         "details": {"type": "object", "description": "Optional additional metadata or parameters."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON instead of Markdown manifest."}},
         "required": ["action_type", "target"]}},
    {"name": "harness_compress_output",
     "description": "Intelligently compress verbose command, test, build, diff, or traceback logs by 70-95% using log skeleton folding and error extraction (dean0x/skim model).",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "Raw uncompressed log, traceback, or command output stream."},
         "kind": {"type": "string", "enum": ["auto", "pytest", "diff", "traceback", "compiler", "generic"], "description": "Log format kind (default: 'auto')."},
         "max_lines": {"type": "integer", "description": "Maximum number of lines in compressed output (default: 60)."},
         "save_raw": {"type": "boolean", "description": "Persist full uncompressed log to disk (.autoharness/logs/) for cascading retrieval (default: true)."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON with statistics instead of formatted Markdown outline."}},
         "required": ["text"]}},
    {"name": "harness_sentinel_verify",
     "description": "Pre-flight and post-flight regression verification with automated rollback guard and AST Anti-Shim detection (Harness² model).",
     "inputSchema": {"type": "object", "properties": {
         "test_command": {"type": "string", "description": "Test command to execute (default: 'pytest')."},
         "auto_rollback": {"type": "boolean", "description": "Automatically revert working directory to baseline snapshot if tests or anti-shims fail (default: false)."},
         "check_shims": {"type": "boolean", "description": "Check for fake implementations, empty stubs, and mock cheats (default: true)."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON instead of formatted Markdown report."}},
         "required": []}},
    {"name": "harness_sentinel_snapshot",
     "description": "Capture repository baseline snapshot before executing risky changes for subsequent atomic rollback.",
     "inputSchema": {"type": "object", "properties": {
         "label": {"type": "string", "description": "Label for the snapshot checkpoint (e.g. 'pre-refactor')."}},
         "required": []}},
    {"name": "harness_sentinel_rollback",
     "description": "Rollback repository to the active or specified baseline snapshot, restoring tracked changes and cleaning untracked files.",
     "inputSchema": {"type": "object", "properties": {
         "snapshot_id": {"type": "string", "description": "Optional snapshot ID to roll back to (defaults to latest active snapshot)."}},
         "required": []}},
    {"name": "harness_compact_session",
     "description": "Dynamically compact and fold session transcript using 4-tier windowing (Anchor preserved, Epoch condensed, Distill filtered, Recent verbatim) ensuring prompt cache / KV-cache stability (AP-5, Harness² model).",
     "inputSchema": {"type": "object", "properties": {
         "transcript_path": {"type": "string", "description": "Optional path to .jsonl session transcript file."},
         "steps": {"type": "array", "description": "Optional list of transcript step objects to compact directly in memory."},
         "session_id": {"type": "string", "description": "Optional session ID for indexing and storage."},
         "keep_last": {"type": "integer", "description": "Number of recent steps to keep 100% verbatim (default: 5)."},
         "epoch_size": {"type": "integer", "description": "Number of steps per epoch condensation bucket (default: 10)."},
         "anchor_steps": {"type": "integer", "description": "Number of initial anchor steps (system prompt / initial goal) preserved 100% verbatim for KV-cache prefix stability (AP-5, default: 1)."},
         "save_disk": {"type": "boolean", "description": "Persist full and compact transcripts to .autoharness/folded/ (default: true)."},
         "respect_kv_breakeven": {"type": "boolean", "description": "Defer compaction if KV-cache recompute penalty exceeds projected savings (default: false)."},
         "remaining_turns": {"type": "integer", "description": "Estimated remaining turns for KV-cache break-even math (default: 8)."},
         "cost_mode": {"type": "string", "enum": ["cloud", "local"], "description": "KV-cache cost model: cloud (price break-even) or local (65% high-water mark)."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON with statistics instead of formatted Markdown outline."}},
         "required": []}},
    {"name": "harness_check_prompt_cache",
     "description": "Audit prompt cache invariants (AP-1 volatile prefix, AP-2 tool schema ordering, AP-4 dynamic tool mutation, AP-5 anchor preservation, AP-15 effort continuity) to prevent KV-cache misses and unexpected cost surges.",
     "inputSchema": {"type": "object", "properties": {
         "system_prompt": {"type": "string", "description": "System instructions text to scan for volatile early tokens (AP-1)."},
         "steps": {"type": "array", "description": "Session transcript steps to verify anchor preservation (AP-5) and effort continuity (AP-15)."},
         "tools": {"type": "array", "description": "Tools list to check deterministic lexicographical ordering (AP-2)."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON dictionary instead of formatted report."}}}},
    {"name": "harness_session_status",
     "description": "Inspect session transcript compaction status, token reduction metrics, and folded transcript archives.",
     "inputSchema": {"type": "object", "properties": {
         "session_id": {"type": "string", "description": "Optional session ID to inspect metrics for."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON with statistics instead of formatted report."}},
         "required": []}},
    {"name": "harness_circuit_status",
     "description": "Inspect and manage in-process circuit breakers and resilience states for MCP servers (SinapsAI model).",
     "inputSchema": {"type": "object", "properties": {
         "server": {"type": "string", "description": "Optional server name to inspect or reset."},
         "reset": {"type": "boolean", "description": "Whether to reset the circuit breaker(s) to CLOSED status (default: false)."}}}},
    {"name": "harness_openspec_status",
     "description": "Inspect OpenSpec compatibility status, active change proposals, delta specifications, and tasks (Fission-AI/OpenSpec).",
     "inputSchema": {"type": "object", "properties": {
         "change": {"type": "string", "description": "Optional specific change proposal name."},
         "raw_json": {"type": "boolean", "description": "Return structured JSON dictionary instead of formatted report."}}}},
    {"name": "harness_openspec_sync",
     "description": "Synchronize pending OpenSpec tasks.md checklist items into AutoHarness followups and Swarm DAG workflow.",
     "inputSchema": {"type": "object", "properties": {
         "change": {"type": "string", "description": "Optional specific change proposal name."}}}},
    {"name": "harness_ontology",
     "description": "Inspect, initialize, query, add to, or validate Ontology 2.0 (.autoharness/ontology.md).",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "description": "show | init | add | query | check (default: show)"},
         "section": {"type": "string", "description": "Section heading for add (default: Glossary)"},
         "term": {"type": "string", "description": "Optional explicit concept term for add"},
         "entry": {"type": "string", "description": "Entry text for add"},
         "query": {"type": "string", "description": "Search query for query"},
         "limit": {"type": "integer", "description": "Maximum entries to return for query"},
         "overwrite": {"type": "boolean", "description": "Overwrite existing ontology.md on init"},
         "raw_json": {"type": "boolean", "description": "Return structured JSON instead of Markdown report."}}}},
    {"name": "harness_truth_audit",
     "description": "Run the Dormant Data Truth Engine or Delayed Assumption Postmortem across git churn, tasks, and followups.",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "description": "audit | postmortem | churn | assumptions (default: audit)"},
         "query": {"type": "string", "description": "Optional topic query for assumptions"},
         "max_commits": {"type": "integer", "description": "Recent commits to inspect for git churn (default: 50)"},
         "min_subsequent_tasks": {"type": "integer", "description": "Subsequent tasks before validating pending assumptions"},
         "raw_json": {"type": "boolean", "description": "Return structured JSON instead of Markdown report."}}}},
    {"name": "harness_skills_list",
     "description": "Lazy Skills over MCP: return only skill names and short descriptions without loading full SKILL.md bodies into context.",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "Optional substring filter on skill name or description."}}}},
    {"name": "harness_skill_load",
     "description": "Lazy Skills over MCP: load a specific skill's SKILL.md (or a single ## section) on demand.",
     "inputSchema": {"type": "object", "properties": {
         "name": {"type": "string", "description": "Skill directory name (e.g. code-frugality)."},
         "section": {"type": "string", "description": "Optional markdown heading (e.g. Steps) to extract only that section."}},
                     "required": ["name"]}},
    {"name": "harness_elicit",
     "description": "Build an MCP Elicitation (elicitation/create) JSON-RPC request payload for structured human-in-the-loop clarification.",
     "inputSchema": {"type": "object", "properties": {
         "message": {"type": "string", "description": "Prompt shown to the user."},
         "requestedSchema": {"type": "object", "description": "JSON Schema describing the requested fields."}},
                     "required": ["message"]}},
    {"name": "harness_read_ref",
     "description": "Read a bounded line slice of a paged-out tool/log output saved under .autoharness/refs/ by its ref_id (lossless demand paging without busting prefix cache).",
     "inputSchema": {"type": "object", "properties": {
         "ref_id": {"type": "string", "description": "Content-addressed reference ID (e.g. ref_a1b2c3d4e5f6)."},
         "start_line": {"type": "integer", "description": "1-based starting line number (default: 1)."},
         "end_line": {"type": "integer", "description": "1-based inclusive ending line number."},
         "max_lines": {"type": "integer", "description": "Maximum lines to return when end_line is omitted (default: 200, max: 500)."}},
         "required": ["ref_id"]}},
]
STARTUP_WAIT = 30.0  # seconds a call waits for a server that is still starting
LIST_CHANGED = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}


def find_project(start: Path) -> Path | None:
    for d in [start, *start.parents]:
        if (d / ".autoharness" / "gateway.json").exists():
            return d
    return None


def _parse_skill_frontmatter(text: str) -> tuple[str, str]:
    """Extract (name, description) from SKILL.md YAML frontmatter without loading the body."""
    if not text.startswith("---"):
        return ("", "")
    end = text.find("\n---", 3)
    if end == -1:
        return ("", "")
    header = text[3:end]
    name = ""
    desc = ""
    for line in header.splitlines():
        if line.startswith("name:"):
            name = line.split(":", 1)[1].strip().strip("\"'")
        elif line.startswith("description:"):
            desc = line.split(":", 1)[1].strip().strip("\"'")
    return (name, desc)


def _skill_roots(project_root: Path) -> list[Path]:
    return [
        project_root / ".autoharness" / "skills",
        project_root / ".agents" / "skills",
        project_root / ".gemini" / "skills",
    ]


def discover_lazy_skills(project_root: Path, query: str = "") -> list[dict[str, str]]:
    """Return compact skill metadata (name, description, source) without full SKILL.md content."""
    root = project_root.resolve()
    seen: set[str] = set()
    items: list[dict[str, str]] = []
    q = query.strip().lower()
    for base in _skill_roots(root):
        if not base.is_dir():
            continue
        for skill_dir in sorted(base.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_md = (skill_dir / "SKILL.md").resolve()
            if not skill_md.is_relative_to(root) or not skill_md.is_file():
                continue
            raw_head = skill_md.read_text(encoding="utf-8", errors="replace")[:2048]
            fm_name, fm_desc = _parse_skill_frontmatter(raw_head)
            sname = fm_name or skill_dir.name
            if sname in seen:
                continue
            if q and q not in sname.lower() and q not in fm_desc.lower():
                continue
            seen.add(sname)
            items.append({
                "name": sname,
                "description": fm_desc,
                "path": skill_md.relative_to(root).as_posix(),
            })
    return items


def load_lazy_skill(project_root: Path, name: str, section: str = "") -> dict[str, str]:
    """Lazily load a skill's SKILL.md (or a specific ## section) by name."""
    clean = name.strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        return {"status": "error", "error": f"invalid skill name: {name!r}"}
    root = project_root.resolve()
    for base in _skill_roots(root):
        if not base.is_dir():
            continue
        cand: Path | None = (base / clean / "SKILL.md").resolve()
        if cand is not None and not (cand.is_relative_to(root) and cand.is_file()):
            # Fallback: match by frontmatter name when directory name differs
            cand = None
            for skill_dir in sorted(base.iterdir()):
                if not skill_dir.is_dir():
                    continue
                md = (skill_dir / "SKILL.md").resolve()
                if not md.is_relative_to(root) or not md.is_file():
                    continue
                fm_name, _ = _parse_skill_frontmatter(md.read_text(encoding="utf-8", errors="replace")[:2048])
                if fm_name == clean:
                    cand = md
                    break
        if cand is None or not cand.is_file():
            continue
        content = cand.read_text(encoding="utf-8", errors="replace")
        if section:
            pat = re.compile(rf"^##+\s+{re.escape(section)}\b.*$", re.M | re.I)
            m = pat.search(content)
            if not m:
                return {"status": "error", "error": f"section {section!r} not found in skill {clean!r}"}
            rest = content[m.start():]
            nxt = re.search(r"\n##\s+", rest[1:])
            content = rest[: nxt.start() + 1] if nxt else rest
        return {
            "status": "ok",
            "name": clean,
            "section": section,
            "path": cand.relative_to(root).as_posix(),
            "content": content.strip(),
        }
    return {"status": "error", "error": f"skill not found: {clean!r}"}


def build_elicitation_request(
    message: str,
    requested_schema: dict,
    request_id: str | int = "elicit-1",
) -> dict:
    """Build an MCP elicitation/create JSON-RPC 2.0 request payload."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "elicitation/create",
        "params": {
            "message": message,
            "requestedSchema": requested_schema,
        },
    }


CALLS_FILE = "gateway.calls.json"


def note_call(project: Path, server: str) -> None:
    """Count a call to an MCP server and when it was last made, so teardown can tell a server the task
    installed from one it used. Both the gateway and the hook (for servers in the agent's own config) write it."""
    path = project / ".autoharness" / CALLS_FILE
    try:
        calls = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        calls = {}
    entry = calls.get(server) if isinstance(calls.get(server), dict) else {}
    calls[server] = {"calls": entry.get("calls", 0) + 1, "last": time.strftime("%Y-%m-%dT%H:%M:%S")}
    try:
        path.write_text(json.dumps(calls, indent=2, ensure_ascii=False) + "\n", "utf-8")
    except OSError:
        pass   # a lost count must never fail the call


def calls(project: Path) -> dict:
    try:
        data = json.loads((project / ".autoharness" / CALLS_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(t: str, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": t}], **({"isError": True} if error else {})}


def native_name(server: str, tool: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"{server}__{tool}")[:64]


class Gateway:
    def __init__(self, project: Path | None, write: Callable[[dict], None], log: Callable[[str], None],
                 stderr=None, client_factory=make_client, start: Path | None = None):
        self.project, self.write, self.log, self.stderr = project, write, log, stderr
        self.start = start  # where to look for the project until it has one (a gateway in the agent's own config)
        self.client_factory = client_factory
        self.configs: dict[str, dict] = {}
        self.clients: dict[str, Any] = {}
        self.status: dict[str, dict] = {}
        self.tools: dict[str, list[dict]] = {}
        self.registry_error: str | None = None
        self.initialized = False
        self._mtime: int | None = None
        self._allow: list[str] = []
        self._lock = threading.RLock()
        self.circuits = CircuitBreakerRegistry()
        self.cache = LRUTtlCache(max_size=256, default_ttl=60.0)
        self.client_capabilities: dict = {}
        self._pending_elicitations: dict[str | int, tuple[threading.Event, dict]] = {}
        self._elicit_lock = threading.Lock()
        self._elicit_seq = 0

    # --- registry and children -------------------------------------------------

    def _registry_file(self) -> Path | None:
        if self.project is None and self.start is not None:
            self.project = find_project(self.start)   # the task adds its first server after the agent started
            if self.project:
                self.log(f"serving {self.project}")
        return self.project / ".autoharness" / "gateway.json" if self.project else None

    def _enforce_hosts(self) -> bool:
        """Follow allowed_hosts: cut off running remote servers it no longer lets through, and boot again
        the ones it blocked once it lets them through."""
        allow = self._allowed_hosts()
        if allow == self._allow:
            return False
        self._allow, cut, back = allow, [], []
        with self._lock:
            for name, cfg in self.configs.items():
                reach = egress.check(cfg, allow)
                blocked = reach["enforced"] and not reach["ok"]
                if blocked and name in self.clients:
                    client = self.clients.pop(name)
                    self.tools[name] = []
                    self.status[name] = {"status": "error", "error": f"blocked: {reach['reason']}"}
                    threading.Thread(target=client.close, daemon=True).start()
                    cut.append(name)
                elif not blocked and self.status.get(name, {}).get("error", "").startswith("blocked:"):
                    self.status[name] = {"status": "starting"}
                    back.append(name)
        for name in back:
            threading.Thread(target=self._boot, args=(name, self.configs[name]), daemon=True).start()
        for name in cut:
            self.log(f"{name}: blocked: allowed_hosts changed")
        if cut:
            self._changed()
        return bool(cut or back)

    def sync(self) -> bool:
        """Bring running servers in line with gateway.json and allowed_hosts. Returns whether anything changed."""
        enforced = self._enforce_hosts()
        enforced = self._retry_approved() or enforced
        path = self._registry_file()
        if path is None or not path.exists():
            if not self.configs:
                return enforced
            self._mtime, wanted = None, {}
        else:
            mtime = path.stat().st_mtime_ns
            if mtime == self._mtime:
                return enforced
            self._mtime = mtime
            try:
                wanted = json.loads(path.read_text("utf-8")).get("servers", {})
                self.registry_error = None
            except ValueError as e:
                self.registry_error = f"gateway.json is not valid JSON ({e}); keeping the previous servers"
                self.log(self.registry_error)
                return enforced
        changed = False
        with self._lock:
            for name in list(self.configs):
                if wanted.get(name) != self.configs[name]:
                    self._stop(name)
                    changed = True
            for name, cfg in wanted.items():
                if name not in self.configs:
                    self.configs[name] = cfg
                    self.status[name] = {"status": "starting"}
                    self.tools[name] = []
                    threading.Thread(target=self._boot, args=(name, cfg), daemon=True).start()
                    changed = True
        if changed:
            self._changed()
        return changed or enforced

    def _retry_approved(self) -> bool:
        """Start the servers that waited for `autoharness gateway approve` once the user approved them."""
        with self._lock:
            proj = self.project
            if proj is None:
                return False
            ready = [(name, cfg) for name, cfg in self.configs.items()
                     if self.status.get(name, {}).get("error", "").startswith("not approved")
                     and approvals.approved(proj, name, cfg)]
            for name, _ in ready:
                self.status[name] = {"status": "starting"}
        for name, cfg in ready:
            threading.Thread(target=self._boot, args=(name, cfg), daemon=True).start()
        return bool(ready)

    def _allowed_hosts(self) -> list[str]:
        if self.project is None:
            return []
        from autoharness import config  # lazy: config pulls in the task environment
        return config.allowed_hosts(self.project)

    def _boot(self, name: str, cfg: dict) -> None:
        client = None
        reach = egress.check(cfg, self._allowed_hosts())
        if reach["enforced"] and not reach["ok"]:
            # the user approved the server when it was added, but allowed_hosts changed since
            with self._lock:
                if self.configs.get(name) is cfg:
                    self.status[name] = {"status": "error", "error": f"blocked: {reach['reason']}"}
            self.log(f"{name}: blocked: {reach['reason']}")
            self._changed()
            return
        if self.project is None or not approvals.approved(self.project, name, cfg):
            # gateway.json may come from a pull: run only what the user approved on this machine
            error = (f"not approved on this machine: check its config in .autoharness/gateway.json, then run "
                     f"`autoharness gateway approve {name}`")
            with self._lock:
                if self.configs.get(name) is cfg:
                    self.status[name] = {"status": "error", "error": error}
            self.log(f"{name}: {error}")
            self._changed()
            return
        try:
            client = self.client_factory(name, cfg, log=self.log, on_tools_changed=self._refresh, stderr=self.stderr)
            client.start()
            tools = client.list_tools()
        except (McpError, OSError) as e:
            if client is not None:
                client.close()
            withheld = withheld_env(cfg.get("env", {})) if "command" in cfg else []
            hint = (f" (not passed from the agent's environment: {', '.join(withheld)}; a server that needs one "
                    f"takes it through its `env` as ${{VAR}})" if withheld else "")
            with self._lock:
                if self.configs.get(name) is cfg:
                    self.status[name] = {"status": "error", "error": str(e) + hint}
            self.log(f"{name}: {e}{hint}")
            self._changed()
            return
        with self._lock:
            if self.configs.get(name) is not cfg:
                client.close()
                return
            self.clients[name], self.tools[name], self.status[name] = client, tools, {"status": "running"}
        self._changed()

    def _stop(self, name: str) -> None:
        client = self.clients.pop(name, None)
        for d in (self.configs, self.status, self.tools):
            d.pop(name, None)
        if client is not None:
            threading.Thread(target=client.close, daemon=True).start()

    def _restart(self, name: str):
        with self._lock:
            cfg = self.configs.get(name)
            old = self.clients.pop(name, None)
            if cfg is None:
                return None
            self.status[name] = {"status": "starting"}
        if old is not None:
            old.close()
        self._boot(name, cfg)
        return self.clients.get(name)

    def _refresh(self, name: str) -> None:
        client = self.clients.get(name)
        if client is None:
            return
        try:
            tools = client.list_tools()
        except McpError as e:
            self.log(f"{name}: refreshing tools failed: {e}")
            return
        with self._lock:
            self.tools[name] = tools
        self._changed()

    def _changed(self) -> None:
        self._write_state()
        if self.initialized:
            self.write(LIST_CHANGED)

    def _write_state(self) -> None:
        if not self.project:
            return
        with self._lock:
            servers = {n: {**s, "tools": len(self.tools.get(n, [])), "circuit": self.circuits.get(n).to_dict()} for n, s in self.status.items()}
        path = self.project / ".autoharness" / "gateway.state.json"
        try:
            path.write_text(json.dumps({"pid": os.getpid(), "updated": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                        "servers": servers}, indent=2, ensure_ascii=False) + "\n", "utf-8")
        except OSError as e:
            self.log(f"could not write {path}: {e}")

    def close_all(self) -> None:
        with self._lock:
            clients = list(self.clients.values())
            self.clients.clear()
        for c in clients:
            c.close()

    # --- tools -----------------------------------------------------------------

    def native_map(self) -> dict[str, tuple[str, str]]:
        out: dict[str, tuple[str, str]] = {}
        with self._lock:
            for server in sorted(self.tools):
                for t in sorted(self.tools[server], key=lambda x: x.get("name", "")):
                    out.setdefault(native_name(server, t["name"]), (server, t["name"]))
        return out

    def _tool_list(self) -> list[dict]:
        listed = list(META_TOOLS)
        with self._lock:
            by_key = {(s, t["name"]): t for s, ts in self.tools.items() for t in ts}
        for native, key in sorted(self.native_map().items(), key=lambda kv: kv[0]):
            t = by_key[key]
            listed.append({"name": native, "description": f"[{key[0]}] {t.get('description', '')}".strip(),
                           "inputSchema": t.get("inputSchema") or {"type": "object"}})
        return listed

    def _describe(self, only: str | None) -> dict:
        reverse = {v: k for k, v in self.native_map().items()}
        servers = {}
        with self._lock:
            for name in sorted(self.status):
                if only and name != only:
                    continue
                st = dict(self.status[name])
                client = self.clients.get(name)
                if st["status"] == "running" and client is not None and not client.alive():
                    st = {"status": "error", "error": "the server process exited; the next call restarts it once"}
                servers[name] = {**st, "transport": "http" if self.configs.get(name, {}).get("type") == "http" else "stdio",
                                 "circuit": self.circuits.get(name).to_dict(),
                                 "tools": [{"name": t["name"], "native_name": reverse.get((name, t["name"])),
                                            "description": t.get("description", ""),
                                            "inputSchema": t.get("inputSchema") or {"type": "object"}}
                                           for t in self.tools.get(name, [])]}
        out = {"project": str(self.project) if self.project else None, "servers": servers}
        if self.registry_error:
            out["registry_error"] = self.registry_error
        if not self.project:
            out["note"] = "no .autoharness/gateway.json found from the gateway's working directory upwards"
        return out

    def _resolve_server(self, name: str | None) -> str | None:
        if not name:
            return None
        with self._lock:
            if name in self.clients or name in self.status:
                return name
            from autoharness.codegen import _sanitize_ident
            for s in self.status:
                if _sanitize_ident(s) == name:
                    return s
        return name

    def _forward(self, server: str | None, tool: str | None, arguments: dict) -> dict:
        server = self._resolve_server(server)
        if server is None:
            return _text("server name is required", True)
        # a server added a moment ago is still starting in the background: the agent's first call waits
        # for it instead of failing, since `add` told the agent it is available now
        deadline = time.monotonic() + STARTUP_WAIT
        while True:
            with self._lock:
                client, st = self.clients.get(server), self.status.get(server)
            if client is not None or not st or st["status"] != "starting" or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        if client is None:
            if st:
                return _text(f"server {server!r} is {st['status']}" + (f": {st['error']}" if st.get("error") else ""), True)
            return _text(f"unknown server {server!r}; call harness_tools to see what is available", True)
        if not client.alive():
            client = self._restart(server)
            if client is None:
                return _text(f"server {server!r} stopped and did not restart: {self.status.get(server, {}).get('error')}", True)
        breaker = self.circuits.get(server or "unknown")
        if not breaker.can_execute():
            return _text(
                f"circuit breaker for server {server!r} is OPEN ({breaker._last_failure_reason or 'repeated failures'}): "
                f"calls failing fast for {breaker.cooldown_seconds:.0f}s to protect stability",
                True,
            )
        if self.project:
            note_call(self.project, server)
        try:
            return breaker.execute(lambda: client.call_tool(tool, arguments))
        except McpError as e:
            return _text(str(e), True)
        except Exception as e:
            return _text(f"tool call failed on {server!r}: {e}", True)

    def _safe_project_path(self, value: str | Path, *, recursive: bool = False) -> Path:
        """Resolve client paths before filesystem access, including existing symlink parents.

        This guards static paths; it is not an OS boundary against concurrent filesystem changes.
        """
        if self.project is None:
            raise ValueError("No project root configured for filesystem access.")
        root = self.project.resolve()
        path = (root / value).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Path outside project boundary: {value}")
        if recursive and path.is_dir():
            for directory, dirs, files in os.walk(path, followlinks=False):
                for entry in dirs + files:
                    candidate = Path(directory) / entry
                    if not candidate.resolve().is_relative_to(root):
                        raise ValueError(f"Path outside project boundary: {candidate}")
                # These dependency/cache trees are excluded by project scanners as well.
                dirs[:] = [d for d in dirs if d not in {".git", ".venv", "venv", "node_modules", "__pycache__"}]
        return path

    def _validate_file_arguments(self, name: str, args: dict) -> dict:
        """Keep file arguments and persisted metadata paths inside the configured project."""
        args = dict(args)
        file_tools = {
            "harness_history_search", "harness_memory_search", "harness_memory_reconcile",
            "harness_codemap", "harness_slots", "harness_drive_status", "harness_drive_run",
            "harness_permissions_status", "harness_permissions_enable", "harness_compress_output",
            "harness_sentinel_verify", "harness_sentinel_snapshot", "harness_sentinel_rollback",
            "harness_compact_session", "harness_session_status", "harness_openspec_status",
            "harness_openspec_sync", "harness_ontology", "harness_truth_audit", "harness_read_ref",
        }
        if self.project and (name in file_tools or name.startswith("harness_swarm_")):
            self._safe_project_path(".autoharness", recursive=True)
        if name == "harness_codemap":
            args["path"] = str(self._safe_project_path(args.get("path") or ".", recursive=True))
        elif name == "harness_slots" and args.get("action") == "diff" and args.get("target"):
            args["target"] = str(self._safe_project_path(args["target"]))
        elif name == "harness_read_ref":
            from autoharness import compression
            ref_id = str(args.get("ref_id") or "")
            if not compression.REF_ID_RE.fullmatch(ref_id):
                raise ValueError(f"Path outside project boundary: invalid ref_id {ref_id!r}")
            self._safe_project_path(Path(".autoharness/refs") / f"{ref_id}.log")
        elif name in {"harness_swarm_status", "harness_swarm_run", "harness_swarm_verify", "harness_swarm_receipts"} and args.get("plan_id"):
            value = str(args["plan_id"])
            direct = self._safe_project_path(value)
            # The loader accepts either a project path or an ID under .autoharness/swarm.
            if direct.is_file():
                args["plan_id"] = str(direct)
            else:
                candidate = self._safe_project_path(Path(".autoharness/swarm") / f"{value}.json")
                fallback = self._safe_project_path(Path(".autoharness/swarm") / value)
                args["plan_id"] = str(candidate if candidate.is_file() else fallback)
        elif name == "harness_compact_session":
            if args.get("transcript_path"):
                args["transcript_path"] = str(self._safe_project_path(args["transcript_path"]))
            if args.get("session_id"):
                sid = str(args["session_id"])
                if Path(sid).name != sid or "/" in sid or "\\" in sid or ":" in sid or sid in {".", ".."}:
                    raise ValueError(f"Path outside project boundary: invalid session ID {sid!r}")
                for suffix in (".full.jsonl", ".compact.jsonl"):
                    self._safe_project_path(Path(".autoharness/folded") / f"{sid}{suffix}")
        if name.startswith("harness_sentinel_"):
            if self.project:
                self._safe_project_path(".", recursive=True)
            snap_id = args.get("snapshot_id")
            if snap_id:
                sid = str(snap_id)
                if Path(sid).name != sid or "/" in sid or "\\" in sid or ":" in sid or sid in {".", ".."}:
                    raise ValueError(f"Path outside project boundary: invalid snapshot ID {sid!r}")
                self._safe_project_path(Path(".autoharness/snapshots") / f"{sid}.json")
            if self.project and (name == "harness_sentinel_rollback" or args.get("auto_rollback")):
                source = self._safe_project_path(
                    Path(".autoharness/snapshots") / f"{snap_id}.json"
                    if snap_id else ".autoharness/sentinel.json"
                )
                if source.is_file():
                    try:
                        payload = json.loads(source.read_text(encoding="utf-8"))
                    except json.JSONDecodeError:
                        payload = {}
                    snapshot = payload if snap_id else payload.get("active_snapshot") if isinstance(payload, dict) else None
                    if isinstance(snapshot, dict) and snapshot.get("id"):
                        self._safe_project_path(Path(".autoharness/snapshots") / f"{snapshot['id']}_backup", recursive=True)
        if name == "harness_simulate_action" and args.get("action_type") in {"file_delete", "file_modify"}:
            args["target"] = str(self._safe_project_path(args.get("target") or "."))
            self._safe_project_path(".", recursive=True)
        if name in {"harness_slots", "harness_openspec_status", "harness_openspec_sync", "harness_permissions_enable"} and self.project:
            # These tools discover files beneath the project rather than accepting one path.
            self._safe_project_path(".", recursive=True)
        return args

    # Explicit allowlist of built-in dispatch targets; validate paths before lookup.
    _HANDLERS: dict[str, str] = {
        "harness_tools": "_handle_tools",
        "harness_call": "_handle_call",
        "harness_search": "_handle_search",
        "harness_execute": "_handle_execute",
        "harness_history_search": "_handle_history_search",
        "harness_memory_search": "_handle_memory_search",
        "harness_memory_reconcile": "_handle_memory_reconcile",
        "harness_codemap": "_handle_codemap",
        "harness_swarm_status": "_handle_swarm_status",
        "harness_swarm_run": "_handle_swarm_run",
        "harness_swarm_verify": "_handle_swarm_verify",
        "harness_swarm_leases": "_handle_swarm_leases",
        "harness_swarm_receipts": "_handle_swarm_receipts",
        "harness_slots": "_handle_slots",
        "harness_drive_status": "_handle_drive_status",
        "harness_drive_run": "_handle_drive_run",
        "harness_update_check": "_handle_update_check",
        "harness_permissions_status": "_handle_permissions_status",
        "harness_permissions_enable": "_handle_permissions_enable",
        "harness_simulate_action": "_handle_simulate_action",
        "harness_compress_output": "_handle_compress_output",
        "harness_sentinel_verify": "_handle_sentinel_verify",
        "harness_sentinel_snapshot": "_handle_sentinel_snapshot",
        "harness_sentinel_rollback": "_handle_sentinel_rollback",
        "harness_compact_session": "_handle_compact_session",
        "harness_read_ref": "_handle_read_ref",
        "harness_check_prompt_cache": "_handle_check_prompt_cache",
        "harness_session_status": "_handle_session_status",
        "harness_circuit_status": "_handle_circuit_status",
        "harness_openspec_status": "_handle_openspec_status",
        "harness_openspec_sync": "_handle_openspec_sync",
        "harness_ontology": "_handle_ontology",
        "harness_truth_audit": "_handle_truth_audit",
        "harness_skills_list": "_handle_skills_list",
        "harness_skill_load": "_handle_skill_load",
        "harness_elicit": "_handle_elicit",
    }

    def _call(self, params: dict) -> dict:
        name, args = params.get("name"), params.get("arguments") or {}
        name_str = str(name) if name is not None else ""
        try:
            args = self._validate_file_arguments(name_str, args)
        except (ValueError, OSError, RuntimeError) as exc:
            return _text(str(exc), error=True)
        handler = self._HANDLERS.get(name_str)
        if handler is not None:
            return getattr(self, handler)(args)
        target = self.native_map().get(name_str)
        if target is None:
            return _text(f"unknown tool {name!r}; call harness_tools to see what is available", True)
        return self._forward(target[0], target[1], args)


    def _handle_tools(self, args: dict) -> dict:
        return _text(json.dumps(self._describe(args.get("server")), ensure_ascii=False, indent=2))

    def _handle_call(self, args: dict) -> dict:
        return self._forward(args.get("server"), args.get("tool"), args.get("arguments") or {})

    def _handle_search(self, args: dict) -> dict:
        from autoharness import codegen
        query = args.get("query")
        with self._lock:
            current_tools = {s: list(ts) for s, ts in self.tools.items()}
        return _text(codegen.search_definitions(query, current_tools))

    def _handle_execute(self, args: dict) -> dict:
        from autoharness import sandbox
        code = args.get("code") or ""
        timeout = float(args.get("timeout") or 30.0)
        res = sandbox.execute(code, forward_fn=self._forward, timeout=timeout)
        if res.get("isError"):
            return _text(res.get("error", "Code Mode execution failed"), error=True)
        output = res.get("result")
        text_repr = json.dumps(output, ensure_ascii=False, indent=2) if isinstance(output, (dict, list)) else str(output if output is not None else "undefined")
        if res.get("logs"):
            logs_repr = "\n".join(res["logs"])
            text_repr = f"--- Logs ---\n{logs_repr}\n--- Result ---\n{text_repr}"
        return _text(text_repr)

    def _handle_history_search(self, args: dict) -> dict:
        from autoharness.context_pruning import search_task_history
        query = args.get("query") or ""
        kind = args.get("kind") or "all"
        max_matches = int(args.get("max_matches") or 5)
        task_dir = None
        if self.project:
            tasks_dir = self.project / ".autoharness" / "tasks"
            if tasks_dir.is_dir():
                task_dirs = sorted([d for d in tasks_dir.iterdir() if d.is_dir()])
                if task_dirs:
                    task_dir = task_dirs[-1]
        if not task_dir:
            return _text("No active task history found on disk.")
        matches = search_task_history(task_dir, query=query, kind=kind, max_matches=max_matches)
        if not matches:
            return _text(f"No matches found for query {query!r} in {kind} logs.")
        snippets = []
        for m in matches:
            snippets.append(f"[{m['category']}] {m['source']} (line {m['line']}):\n{m['snippet']}")
        return _text("\n\n".join(snippets))

    def _handle_memory_search(self, args: dict) -> dict:
        from autoharness import memory, vector
        query = args.get("query") or ""
        kind = args.get("kind")
        mode = args.get("mode") or "hybrid"
        limit = int(args.get("limit") or 5)
        if not self.project:
            return _text("No project root configured for memory search.")
        con = memory.get_memory_db(self.project)
        try:
            if mode == "vector":
                results = vector.search_vectors(con, query, kind=kind, limit=limit)
            elif mode == "fts":
                results = memory.search_memory(con, query, kind=kind, limit=limit)
            else:  # hybrid
                results = vector.hybrid_search(con, query, kind=kind, limit=limit)
        finally:
            con.close()
        if not results:
            return _text(f"No memory entries found for query {query!r} in mode {mode!r}.")
        formatted = []
        for r in results:
            score_str = f"RRF: {r.get('rrf_score')}" if "rrf_score" in r else (f"Vector: {r.get('vector_score')}" if "vector_score" in r else f"BM25: {r.get('score')}")
            formatted.append(f"[{r['kind'].upper()}] {r['title']} (source: {r['source']}, {score_str}):\n{r['content']}")
        return _text("\n\n---\n\n".join(formatted))

    def _handle_memory_reconcile(self, args: dict) -> dict:
        from autoharness import memory
        if not self.project:
            return _text("No project root configured for memory reconciliation.")
        prune = bool(args.get("prune_orphans", False))
        kind = args.get("kind")
        raw_json = bool(args.get("raw_json", False))
        res = memory.reconcile_memory_drift(self.project, prune_orphans=prune, kind=kind)
        if raw_json:
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        report = memory.format_memory_reconcile_report(res)
        return _text(report)

    def _handle_codemap(self, args: dict) -> dict:
        from autoharness import codemap
        rel_path = args.get("path") or "."
        query = args.get("query")
        raw_json = bool(args.get("raw_json"))
        check_policy = bool(args.get("policy"))
        check_shims = bool(args.get("check_shims"))
        check_arch = bool(args.get("arch"))
        impact_sym = args.get("impact")
        callers_sym = args.get("callers")
        root = Path(rel_path)
        if check_shims:
            shims = codemap.detect_anti_shims(root) if root.is_file() else codemap.scan_ast_policies(root, include_anti_shims=True)
            shims_only = [v for v in shims if v.get("rule") in ("EMPTY_STUB_BODY", "TRIVIAL_RETURN_STUB", "NOT_IMPLEMENTED_STUB", "TRIVIAL_ASSERTION_CHEAT")]
            if raw_json:
                return _text(json.dumps({"total_shims": len(shims_only), "shims": shims_only}, ensure_ascii=False, indent=2))
            return _text(codemap.format_anti_shim_report(shims_only))
        if check_policy:
            violations = codemap.scan_ast_policies(root)
            return _text(json.dumps({"total_violations": len(violations), "violations": violations}, ensure_ascii=False, indent=2))
        cmap = codemap.generate_codemap(root)
        if check_arch:
            dep_graph = codemap.build_dependency_graph(cmap)
            cycles = codemap.detect_architecture_cycles(dep_graph)
            violations = codemap.detect_boundary_violations(dep_graph)
            arch_data = {
                "modules_count": len(dep_graph["modules"]),
                "edges_count": len(dep_graph["edges"]),
                "cycles": cycles,
                "violations": violations,
                "dep_graph": dep_graph,
            }
            if raw_json:
                return _text(json.dumps(arch_data, ensure_ascii=False, indent=2))
            return _text(codemap.format_architecture_report(arch_data))
        if impact_sym:
            call_graph = codemap.build_call_graph(cmap)
            impact_data = codemap.analyze_impact(call_graph, impact_sym)
            if raw_json:
                return _text(json.dumps(impact_data, ensure_ascii=False, indent=2))
            return _text(codemap.format_impact_report(impact_data))
        if callers_sym:
            call_graph = codemap.build_call_graph(cmap)
            callers = codemap.find_callers(call_graph, callers_sym)
            return _text(json.dumps({"symbol": callers_sym, "callers_count": len(callers), "callers": callers}, ensure_ascii=False, indent=2))
        if query:
            matches = codemap.search_codemap(cmap, query)
            if not matches:
                return _text(f"No symbols found matching {query!r}.")
            return _text(json.dumps(matches, ensure_ascii=False, indent=2))
        if raw_json:
            return _text(json.dumps(cmap, ensure_ascii=False, indent=2))
        return _text(codemap.format_codemap_tree(cmap))

    def _handle_swarm_status(self, args: dict) -> dict:
        name = "harness_swarm_status"
        from autoharness import swarm
        plan_id = args.get("plan_id")
        if not self.project:
            return _text("No project root configured for swarm operations.")
        if not plan_id:
            plans = swarm.list_swarm_plans(self.project)
            if not plans:
                return _text("No swarm plans found in .autoharness/swarm/.")
            plan_id = plans[0]["id"]
        try:
            plan_id = self._validate_file_arguments(name, {"plan_id": plan_id})["plan_id"]
            plan = swarm.load_swarm_plan(plan_id, self.project)
            return _text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
        except Exception as e:
            return _text(f"Error loading swarm plan: {e}", error=True)

    def _handle_swarm_run(self, args: dict) -> dict:
        name = "harness_swarm_run"
        from autoharness import swarm
        plan_id = args.get("plan_id")
        parallel = int(args.get("parallel") or 4)
        if not self.project:
            return _text("No project root configured for swarm operations.")
        if not plan_id:
            plans = swarm.list_swarm_plans(self.project)
            if not plans:
                return _text("No swarm plans found to execute.")
            plan_id = plans[0]["id"]
        try:
            plan_id = self._validate_file_arguments(name, {"plan_id": plan_id})["plan_id"]
            plan = swarm.load_swarm_plan(plan_id, self.project)
            executed = swarm.execute_swarm_plan(plan, self.project, max_parallel=parallel)
            summary = {
                "plan_id": executed.id,
                "status": executed.status,
                "tasks": {tid: t.status for tid, t in executed.tasks.items()},
            }
            return _text(json.dumps(summary, ensure_ascii=False, indent=2))
        except Exception as e:
            return _text(f"Swarm execution failed: {e}", error=True)

    def _handle_swarm_verify(self, args: dict) -> dict:
        name = "harness_swarm_verify"
        from autoharness import swarm
        plan_id = args.get("plan_id")
        raw_json = bool(args.get("raw_json"))
        if not self.project:
            return _text("No project root configured for swarm operations.", error=True)
        if not plan_id:
            plans = swarm.list_swarm_plans(self.project)
            if not plans:
                return _text("No swarm plans found to verify.", error=True)
            plan_id = plans[0]["id"]
        try:
            plan_id = self._validate_file_arguments(name, {"plan_id": plan_id})["plan_id"]
            plan = swarm.load_swarm_plan(plan_id, self.project)
            report = swarm.verify_swarm_plan_contracts(plan, self.project)
            if raw_json:
                return _text(json.dumps(report, ensure_ascii=False, indent=2))
            return _text(swarm.format_swarm_verify_report(report))
        except Exception as e:
            return _text(f"Swarm verification failed: {e}", error=True)

    def _handle_swarm_leases(self, args: dict) -> dict:
        from autoharness import swarm
        if not self.project:
            return _text("No project root configured for swarm operations.", error=True)
        plan_id = args.get("plan_id")
        mgr = swarm.IntentLeaseManager(self.project)
        leases = mgr.list_active_leases(plan_id)
        return _text(json.dumps({"plan_id": plan_id, "active_leases": leases}, ensure_ascii=False, indent=2))

    def _handle_swarm_receipts(self, args: dict) -> dict:
        name = "harness_swarm_receipts"
        from autoharness import swarm
        if not self.project:
            return _text("No project root configured for swarm operations.", error=True)
        plan_id = args.get("plan_id")
        if not plan_id:
            plans = swarm.list_swarm_plans(self.project)
            if not plans:
                return _text("No swarm plans found.", error=True)
            plan_id = plans[0]["id"]
        try:
            plan_id = self._validate_file_arguments(name, {"plan_id": plan_id})["plan_id"]
            plan = swarm.load_swarm_plan(plan_id, self.project)
            results = {}
            for tid, t in plan.tasks.items():
                if t.receipt:
                    results[tid] = swarm.verify_completion_receipt(t.receipt, self.project, t)
            return _text(json.dumps({"plan_id": plan.id, "receipts": results}, ensure_ascii=False, indent=2))
        except Exception as e:
            return _text(f"Receipt inspection failed: {e}", error=True)

    def _handle_slots(self, args: dict) -> dict:
        from autoharness import slots, probe
        action = args.get("action") or "inspect"
        raw_json = bool(args.get("raw_json"))
        root = self.project or Path(".")
        if action == "probe":
            k = int(args.get("k") or 2)
            base_slots = slots.inspect_harness_slots(root)
            probe_res = probe.run_propose_probe_compose(base_slots, task_prompt="Gateway MCP probe execution", k=k)
            if raw_json:
                return _text(json.dumps(probe_res, ensure_ascii=False, indent=2))
            return _text(probe.format_probe_report(probe_res))
        if action == "export":
            data = slots.export_harness_slots(root)
            return _text(json.dumps(data, ensure_ascii=False, indent=2))
        if action == "diff":
            tgt = args.get("target")
            if not tgt or not Path(tgt).is_file():
                return _text(f"Target slots file not found: {tgt}", error=True)
            try:
                head_slots = json.loads(Path(tgt).read_text(encoding="utf-8"))
            except Exception as e:
                return _text(f"Failed to parse target slots file: {e}", error=True)
            base_slots = slots.inspect_harness_slots(root)
            d_res = slots.diff_harness_slots(base_slots, head_slots)
            return _text(json.dumps(d_res, ensure_ascii=False, indent=2))
        # default: inspect
        data = slots.inspect_harness_slots(root)
        if raw_json:
            return _text(json.dumps(data, ensure_ascii=False, indent=2))
        return _text(slots.format_slots_report(data))

    def _handle_drive_status(self, args: dict) -> dict:
        from autoharness import drive
        if not self.project:
            return _text("No project root configured for drive.")
        state = drive.load_drive_state(self.project)
        queue = drive.get_drive_queue(self.project)
        summary = {
            "drive_status": state.get("status", "idle"),
            "session_id": state.get("session_id"),
            "open_queue_count": len(queue),
            "completed_count": len(state.get("completed", [])),
            "failed_count": len(state.get("failed", [])),
            "queue": queue[:5],
        }
        return _text(json.dumps(summary, indent=2, ensure_ascii=False))

    def _handle_drive_run(self, args: dict) -> dict:
        from autoharness import drive
        if not self.project:
            return _text("No project root configured for drive.")
        max_tasks = int(args.get("max_tasks") or 3)
        dry_run = bool(args.get("dry_run"))
        followup_id = args.get("followup_id")
        if followup_id is not None:
            followup_id = int(followup_id)
        test_cmd = args.get("test_command")
        res = drive.run_drive_loop(self.project, max_tasks=max_tasks, dry_run=dry_run, followup_id=followup_id, test_command=test_cmd)
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_update_check(self, args: dict) -> dict:
        from autoharness import updater
        repo = args.get("repo") or updater.DEFAULT_REPO
        res = updater.check_for_updates(repo=repo)
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_permissions_status(self, args: dict) -> dict:
        from autoharness import permissions
        if not self.project:
            return _text("No project root configured for permissions.")
        from autoharness.env import Project
        proj = Project(self.project)
        res = permissions.check_agent_permissions(proj)
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_permissions_enable(self, args: dict) -> dict:
        from autoharness import permissions
        if not self.project:
            return _text("No project root configured for permissions.")
        from autoharness.env import Project
        proj = Project(self.project)
        res = permissions.enable_project_permissions(proj)
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_simulate_action(self, args: dict) -> dict:
        from autoharness import consequence
        action_type = args.get("action_type", "command")
        target_val = args.get("target", "")
        details = args.get("details", {})
        raw_json = bool(args.get("raw_json"))
        sim = consequence.simulate_action(action_type, target_val, details, project_root=self.project)
        if raw_json:
            return _text(json.dumps(sim, indent=2, ensure_ascii=False))
        return _text(consequence.format_consequence_manifest(sim))

    def _handle_compress_output(self, args: dict) -> dict:
        from autoharness import compression
        raw_text = args.get("text", "")
        kind = args.get("kind", "auto")
        max_lines = args.get("max_lines", 60)
        save_raw = bool(args.get("save_raw", True))
        raw_json = bool(args.get("raw_json"))
        save_dir = str(self.project) if self.project else None
        res = compression.compress_output(
            raw_text,
            kind=kind,
            max_lines=max_lines,
            save_raw=save_raw,
            save_dir=save_dir
        )
        if raw_json:
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        return _text(compression.format_compressed_report(res))

    def _handle_sentinel_verify(self, args: dict) -> dict:
        from autoharness import sentinel
        if not self.project:
            return _text("No project root configured for sentinel verification.", error=True)
        test_cmd = args.get("test_command", "pytest")
        auto_rollback = bool(args.get("auto_rollback", False))
        check_shims = bool(args.get("check_shims", True))
        raw_json = bool(args.get("raw_json", False))
        res = sentinel.run_sentinel_verification(
            self.project,
            test_command=test_cmd,
            auto_rollback=auto_rollback,
            check_shims=check_shims
        )
        if raw_json:
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        return _text(sentinel.format_sentinel_report(res))

    def _handle_sentinel_snapshot(self, args: dict) -> dict:
        from autoharness import sentinel
        if not self.project:
            return _text("No project root configured for sentinel snapshot.", error=True)
        label = args.get("label", "checkpoint")
        snap = sentinel.capture_snapshot(self.project, label=label)
        return _text(json.dumps(snap, indent=2, ensure_ascii=False))

    def _handle_sentinel_rollback(self, args: dict) -> dict:
        from autoharness import sentinel
        if not self.project:
            return _text("No project root configured for sentinel rollback.", error=True)
        snap_id = args.get("snapshot_id")
        res = sentinel.rollback_to_snapshot(self.project, snapshot_id=snap_id)
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_compact_session(self, args: dict) -> dict:
        from autoharness import context_pruning
        steps = args.get("steps")
        transcript_path = args.get("transcript_path")
        session_id = args.get("session_id")
        keep_last = int(args.get("keep_last") or 5)
        epoch_size = int(args.get("epoch_size") or 10)
        anchor_steps = int(args.get("anchor_steps", 1))
        save_disk = bool(args.get("save_disk", True))
        raw_json = bool(args.get("raw_json", False))

        transcript_source = None
        if steps is not None:
            transcript_source = steps
        elif transcript_path:
            transcript_source = (self.project / transcript_path) if (self.project and not Path(transcript_path).is_absolute()) else Path(transcript_path)
        elif self.project:
            folded_base = self.project / ".autoharness" / "folded"
            potential = list(folded_base.glob("*.full.jsonl")) if folded_base.is_dir() else []
            if potential:
                transcript_source = potential[0]

        if transcript_source is None:
            return _text("No transcript path or steps provided for session compaction.", error=True)

        res = context_pruning.compact_session_transcript(
            transcript_source,
            project_root=self.project,
            session_id=session_id,
            keep_last=keep_last,
            epoch_size=epoch_size,
            anchor_steps=anchor_steps,
            save_disk=save_disk,
            respect_kv_breakeven=bool(args.get("respect_kv_breakeven", False)),
            remaining_turns=int(args.get("remaining_turns", 8)),
            cost_mode=str(args.get("cost_mode", "cloud")),
        )
        if raw_json:
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        return _text(context_pruning.format_compaction_report(res))

    def _handle_read_ref(self, args: dict) -> dict:
        if not self.project:
            return _text("No project root configured for ref reading.", error=True)
        from autoharness import compression
        ref_id = str(args.get("ref_id") or "")
        try:
            start_line = int(args.get("start_line") or 1)
            end_line = int(args["end_line"]) if args.get("end_line") is not None else None
            max_lines = int(args.get("max_lines") or 200)
        except (ValueError, TypeError) as e:
            return _text(f"Invalid line range argument: {e}", error=True)
        try:
            res = compression.read_ref(
                ref_id,
                project_root=self.project,
                start_line=start_line,
                end_line=end_line,
                max_lines=max_lines,
            )
        except ValueError as e:
            return _text(str(e), error=True)
        if res.get("status") == "error":
            return _text(res.get("error", "Ref not found"), error=True)
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_check_prompt_cache(self, args: dict) -> dict:
        from autoharness import context_pruning
        raw_json = bool(args.get("raw_json", False))
        res = context_pruning.check_prompt_cache_invariants(
            steps=args.get("steps"),
            system_prompt=args.get("system_prompt"),
            tools=args.get("tools"),
        )
        if raw_json:
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        lines = [f"## Prompt Cache Invariants Audit: `{res['status'].upper()}`"]
        lines.append(f"- **Cache Friendly:** `{res['cache_friendly']}`")
        lines.append(f"- **Total Violations:** {res['total_violations']}")
        if res["violations"]:
            lines.append("\n### Detected Invariant Violations:")
            for v in res["violations"]:
                lines.append(f"- **[{v['rule_id']}] ({v['severity']}) {v['issue']}**")
                lines.append(f"  - *Fix:* {v['fix']}")
                lines.append(f"  - *Evidence:* `{v['evidence']}`")
        return _text("\n".join(lines))

    def _handle_session_status(self, args: dict) -> dict:
        from autoharness import context_pruning
        session_id = args.get("session_id")
        raw_json = bool(args.get("raw_json", False))
        if not self.project:
            return _text("No project root configured for session compaction status.", error=True)
        res = context_pruning.get_session_compaction_status(
            self.project,
            session_id=session_id
        )
        if raw_json:
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        lines = [f"## Compaction Status for Session: {res.get('session_id') or 'all'}"]
        lines.append(f"- **Total Folded Sessions:** {res.get('sessions_count', 0)}")
        lines.append(f"- **Total Tokens Saved:** ~{res.get('total_tokens_saved', 0):,}")
        if res.get("session"):
            s = res["session"]
            lines.append(f"- **Original Steps:** {s.get('original_steps', 0)}")
            lines.append(f"- **Compacted Steps:** {s.get('compact_steps', 0)}")
            lines.append(f"- **Est. Original Tokens:** {s.get('estimated_original_tokens', 0):,}")
            lines.append(f"- **Est. Compacted Tokens:** {s.get('estimated_compact_tokens', 0):,}")
            lines.append(f"- **Token Savings:** {s.get('compression_ratio', 0.0):.1f}%")
            lines.append(f"- **Compact Path:** `{s.get('compact_file')}`")
        return _text("\n".join(lines))

    def _handle_circuit_status(self, args: dict) -> dict:
        srv = args.get("server")
        rst = bool(args.get("reset"))
        if rst:
            if srv:
                ok = self.circuits.reset(srv)
                return _text(f"Circuit breaker for server {srv!r} reset: {ok}")
            self.circuits.reset_all()
            return _text("All circuit breakers reset to CLOSED status.")
        if srv:
            return _text(json.dumps(self.circuits.get(srv).to_dict(), indent=2))
        return _text(json.dumps({"circuits": self.circuits.all_states(), "cache": self.cache.stats()}, indent=2))

    def _handle_openspec_status(self, args: dict) -> dict:
        from autoharness import openspec
        if not self.project:
            return _text("No project root configured for OpenSpec status.", error=True)
        ch_name = args.get("change")
        raw_json = bool(args.get("raw_json", False))
        if ch_name:
            ch = openspec.get_change(self.project, ch_name)
            if not ch:
                return _text(f"OpenSpec change {ch_name!r} not found.", error=True)
            return _text(json.dumps(ch, indent=2, ensure_ascii=False))
        ws = openspec.detect_workspace(self.project)
        if raw_json:
            return _text(json.dumps(ws, indent=2, ensure_ascii=False))
        return _text(openspec.format_openspec_status(ws))

    def _handle_openspec_sync(self, args: dict) -> dict:
        from autoharness import openspec
        if not self.project:
            return _text("No project root configured for OpenSpec sync.", error=True)
        from autoharness.env import Project
        proj = Project(self.project)
        res = openspec.sync_tasks_to_followups(proj, args.get("change"))
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_ontology(self, args: dict) -> dict:
        from autoharness import ontology
        if not self.project:
            return _text("No project root configured for ontology.", error=True)
        action = str(args.get("action") or "show")
        if action not in ("show", "status", "init", "add", "query", "check"):
            return _text(f"Unknown harness_ontology action: {action!r}", error=True)
        raw_json = bool(args.get("raw_json", False))
        try:
            if action == "init":
                res = ontology.init_ontology(self.project, overwrite=bool(args.get("overwrite", False)))
            elif action == "add":
                entry = str(args.get("entry") or "").strip()
                if not entry:
                    return _text("`entry` is required for harness_ontology add.", error=True)
                res = ontology.add_ontology_entry(
                    self.project,
                    section=str(args.get("section") or "Glossary"),
                    entry=entry,
                    term=str(args.get("term") or ""),
                )
            elif action == "query":
                raw_lim = args.get("limit")
                if isinstance(raw_lim, bool):
                    return _text(f"Invalid limit: {raw_lim!r}", error=True)
                lim = 8 if raw_lim is None else int(raw_lim)
                res = ontology.query_ontology(
                    self.project,
                    query=str(args.get("query") or ""),
                    limit=lim,
                )
            elif action == "check":
                res = ontology.validate_ontology(self.project)
            else:
                res = ontology.load_ontology(self.project)
        except (HarnessError, TypeError, ValueError, OSError) as exc:
            return _text(f"harness_ontology error: {exc}", error=True)
        if raw_json or action in ("init", "add", "check"):
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        return _text(ontology.format_ontology_report(res) if action in ("show", "status") else json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_truth_audit(self, args: dict) -> dict:
        from autoharness import truth
        if not self.project:
            return _text("No project root configured for truth audit.", error=True)
        action = str(args.get("action") or "audit")
        if action not in ("audit", "postmortem", "churn", "assumptions"):
            return _text(f"Unknown harness_truth_audit action: {action!r}", error=True)
        raw_json = bool(args.get("raw_json", False))
        try:
            raw_commits = args.get("max_commits")
            raw_min = args.get("min_subsequent_tasks")
            if isinstance(raw_commits, bool) or isinstance(raw_min, bool):
                return _text("Invalid boolean value for integer argument.", error=True)
            max_commits = 50 if raw_commits is None else int(raw_commits)
            min_sub = 1 if raw_min is None else int(raw_min)
            if action == "postmortem":
                res = truth.run_postmortem(self.project, min_subsequent_tasks=min_sub)
            elif action == "churn":
                res = truth.git_churn_stats(self.project, max_commits=max_commits)
            elif action == "assumptions":
                q = str(args.get("query") or "").strip()
                items = truth.relevant_assumptions(self.project, q, limit=20) if q else truth.load_assumptions(self.project.resolve())
                res = {"status": "ok", "count": len(items), "items": items}
            else:
                res = truth.analyze_dormant_signals(self.project, max_commits=max_commits)
        except (HarnessError, TypeError, ValueError, OSError) as exc:
            return _text(f"harness_truth_audit error: {exc}", error=True)
        if raw_json or action in ("churn", "assumptions"):
            return _text(json.dumps(res, indent=2, ensure_ascii=False))
        return _text(truth.format_truth_report(res))

    def _handle_skills_list(self, args: dict) -> dict:
        root = self.project or self.start
        if not root:
            return _text("No project root configured for skills discovery.", error=True)
        q = str(args.get("query") or "").strip().lower()
        items = discover_lazy_skills(root, query=q)
        return _text(json.dumps({"status": "ok", "count": len(items), "skills": items}, indent=2, ensure_ascii=False))

    def _handle_skill_load(self, args: dict) -> dict:
        root = self.project or self.start
        if not root:
            return _text("No project root configured for skill loading.", error=True)
        skill_name = str(args.get("name") or "").strip()
        section = str(args.get("section") or "").strip()
        res = load_lazy_skill(root, skill_name, section=section)
        if res.get("status") != "ok":
            return _text(res.get("error", "skill load failed"), error=True)
        return _text(json.dumps(res, indent=2, ensure_ascii=False))

    def _handle_elicit(self, args: dict) -> dict:
        msg_text = str(args.get("message") or "").strip()
        if not msg_text:
            return _text("`message` is required for harness_elicit.", error=True)
        schema = args.get("requestedSchema")
        if schema is not None and not isinstance(schema, dict):
            return _text("`requestedSchema` must be a JSON object.", error=True)
        raw_to = args.get("timeout")
        timeout_s = 30.0 if raw_to is None else float(raw_to)
        res = self.elicit(msg_text, schema or {"type": "object", "properties": {}}, timeout=timeout_s)
        return _text(json.dumps(res, indent=2, ensure_ascii=False), error=(res.get("status") == "error"))

    def elicit(self, message: str, requested_schema: dict | None = None, timeout: float = 30.0) -> dict:
        """Send an MCP elicitation/create request to the client and await its response."""
        schema = requested_schema or {"type": "object", "properties": {}}
        if "elicitation" not in self.client_capabilities or self.client_capabilities.get("elicitation") is None:
            req = build_elicitation_request(message, schema)
            return {"status": "unsupported", "reason": "client did not declare capabilities.elicitation", "elicitation_request": req}
        with self._elicit_lock:
            self._elicit_seq += 1
            req_id = f"elicit-{self._elicit_seq}"
            ev = threading.Event()
            holder: dict = {}
            self._pending_elicitations[req_id] = (ev, holder)
        req = build_elicitation_request(message, schema, request_id=req_id)
        try:
            self.write(req)
            if not ev.wait(max(0.01, timeout)):
                return {"status": "error", "error": f"elicitation request {req_id} timed out after {timeout}s"}
        finally:
            with self._elicit_lock:
                self._pending_elicitations.pop(req_id, None)
        if "error" in holder:
            return {"status": "error", "error": holder["error"]}
        result = holder.get("result") or {}
        return {
            "status": "ok",
            "action": result.get("action", "cancel"),
            "content": result.get("content", {}),
        }

    # --- JSON-RPC --------------------------------------------------------------

    def handle(self, msg: dict) -> dict | None:
        method, rid = msg.get("method"), msg.get("id")
        if method is None:
            if rid is not None:
                with self._elicit_lock:
                    pending = self._pending_elicitations.get(rid)
                if pending is not None:
                    ev, holder = pending
                    holder.update(msg)
                    ev.set()
            return None
        if rid is None:
            if method == "notifications/initialized":
                self.initialized = True
            return None
        try:
            if method == "initialize":
                params = msg.get("params") or {}
                self.client_capabilities = dict(params.get("capabilities") or {})
                asked = params.get("protocolVersion")
                result = {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                          "capabilities": {"tools": {"listChanged": True}},
                          "serverInfo": {"name": "autoharness", "version": __version__},
                          "instructions": INSTRUCTIONS}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self._tool_list()}
            elif method == "tools/call":
                result = self._call(msg.get("params", {}))
            else:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        except Exception as e:  # never let one request kill the gateway
            self.log(f"{method} failed: {e!r}")
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": str(e)}}
        return {"jsonrpc": "2.0", "id": rid, "result": result}


def serve(start: Path | None = None) -> int:
    """Run the gateway on stdin/stdout until the agent closes stdin."""
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", newline="\n")
    project = find_project((start or Path.cwd()).resolve())
    log_file = open(project / ".autoharness" / "gateway.log", "a", encoding="utf-8") if project else None
    out_lock = threading.Lock()

    def write(msg: dict) -> None:
        with out_lock:
            sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def log(line: str) -> None:
        stamped = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}"
        print(stamped, file=sys.stderr, flush=True)
        if log_file:
            log_file.write(stamped + "\n")
            log_file.flush()

    gw = Gateway(project, write, log, stderr=log_file, start=(start or Path.cwd()).resolve())
    gw.sync()
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(1.0):
            try:
                gw.sync()
            except Exception as e:
                log(f"sync failed: {e!r}")

    threading.Thread(target=watch, daemon=True).start()
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
                continue
            if msg.get("method") == "tools/call":      # calls can be slow: do not block pings and lists
                def _dispatch(m: dict = msg) -> None:
                    if (r := gw.handle(m)) is not None:
                        write(r)
                threading.Thread(target=_dispatch, daemon=True).start()
                continue
            resp = gw.handle(msg)
            if resp is not None:
                write(resp)
    finally:
        stop.set()
        gw.close_all()
        if log_file:
            log_file.close()
    return 0
