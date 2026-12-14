"""Installed agent tools and brief coverage, shared by commands and hooks."""
from __future__ import annotations

import json
import re
from pathlib import Path

from autoharness import agents, library

DOMAIN = re.compile(r"^(?P<area>[^:]+):\s*(?P<how>skill|mcp|create)\s+(?P<name>[\w@.:/-]+)[^(]*"
                    r"\(\s*searched:\s*(?P<query>[^)]+)\)\s*$", re.IGNORECASE)


def _agent_skills(project, plugins: bool = True) -> list[Path]:
    """The SKILL.md files the agent loads on its own: the project's and the user's skills, and its plugins'."""
    agent = agents.get(project.agent_name)
    found = [p for d in (agent.skills_path(project.root), agent.user_skills_path()) if d.is_dir()
             for p in d.glob("*/SKILL.md")]
    plugin_dir = agent.user_skills_path().parent / "plugins"
    if plugins and plugin_dir.is_dir():
        found += [p for p in plugin_dir.rglob("SKILL.md") if p.parent.parent.name == "skills"]
    return found


def _agent_mcp_servers(project) -> list[str]:
    """All MCP server names known, installed, or built into the agent or project."""
    servers = set()
    try:
        for b in agents.builtin_mcp(project.agent.name):
            servers.add(b.name)
    except (OSError, ValueError, agents.AgentError):
        servers = set()
    kept_mcp = project.kept().get("mcp", {})
    if isinstance(kept_mcp, dict):
        servers.update(kept_mcp.keys())
    elif isinstance(kept_mcp, (list, set, tuple)):
        servers.update(kept_mcp)
    for store in (project.agent.mcp_store(project.root), project.agent.user_mcp_store()):
        if store is not None and hasattr(store, "names"):
            try:
                servers.update(store.names())
            except (OSError, ValueError, agents.AgentError):
                continue
    if project.agent.name == "claude":
        claude_json = Path.home() / ".claude.json"
        if claude_json.exists():
            try:
                data = json.loads(claude_json.read_text("utf-8") or "{}")
                if isinstance(data.get("mcpServers"), dict):
                    servers.update(data["mcpServers"].keys())
            except (OSError, json.JSONDecodeError, TypeError):
                return sorted(servers)
    return sorted(servers)


def _skills_not_installed(project, task, templates: bool = True) -> list[str]:
    """The skills and MCP servers the brief's areas are covered by that are not installed (for this task, kept in
    the project, or already in the agent's config): an area is covered by what is in use,
    not by its name. `templates` also names generated skills still left unfilled."""
    lock = task.skills_lock()
    have = set(lock) | set(project.kept()["skills"]) | {p.parent.name for p in _agent_skills(project)}
    missing = []
    for name, entry in (lock.items() if templates else ()):
        skill_md = task.skills_dir / name / "SKILL.md"
        if (entry.get("source") == "generated" and name not in task.info().get("planned_skills", [])
                and skill_md.is_file() and library.FILL_MARKER in skill_md.read_text("utf-8")):
            missing.append(f"skill `{name}` is still an unfilled template: fill in every section from the sources "
                           "you read before it counts for an area")
    for entry in task.info().get("brief", {}).get("domains", "").split(";"):
        m = DOMAIN.match(entry.strip())
        if m and m["how"].lower() == "skill":
            raw_skill = m["name"].strip()
            name = raw_skill[6:] if raw_skill.lower().startswith("local:") else raw_skill.split("@")[-1]
            if name not in have and name not in task.info().get("planned_skills", []):
                # The personal library is a source, not a directory loaded by the current agent.
                spec = f"local:{name}" if raw_skill == name and library.exists(name) else raw_skill
                missing.append(f"area `{m['area'].strip()}` is covered by skill `{m['name']}`, not installed: "
                               f"`autoharness inspect skill {spec}`, then `autoharness add skill {spec}`; if it "
                               "cannot be installed or vetting rejects it, record the brief again with another "
                               "candidate from your searches for that area, or `create` a skill for it")
        elif m and m["how"].lower() == "mcp":
            raw_name = m["name"].strip()
            name = raw_name.rsplit("/", 1)[-1]
            installed = {s.lower() for s in _agent_mcp_servers(project)} | {s.lower() for s in task.mcp_lock()}
            stores = [project.agent.mcp_store(project.root), project.agent.user_mcp_store()]
            if not (name.lower() in installed or raw_name.lower() in installed
                    or any(s is not None and (s.has(name) or s.has(raw_name)) for s in stores)):
                missing.append(f"area `{m['area'].strip()}` is covered by MCP server `{m['name']}`, not installed: "
                               f"`autoharness inspect mcp {m['name']}`, then `autoharness add mcp {m['name']}`, and "
                               "use it (through harness_call when it was added through the gateway); if it cannot "
                               "be installed, record the brief again with another server from your searches")
    return missing


