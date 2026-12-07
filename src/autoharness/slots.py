"""Read-only inventory of harness configuration grouped into eight reporting slots."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CANONICAL_SLOTS: tuple[str, ...] = (
    "system_prompt",
    "guardrails",
    "memory",
    "skills",
    "tool_guidance",
    "scripts",
    "subagents",
    "middleware",
)

SLOT_DESCRIPTIONS: dict[str, str] = {
    "system_prompt": "Core role, reasoning format, and primary objectives.",
    "guardrails": "Safety boundaries, invariants, and destructive action controls.",
    "memory": "Persistent knowledge, lessons learned, and architectural rulings.",
    "skills": "Modular procedural capabilities and external tool skills.",
    "tool_guidance": "Instructions, rate limits, and schemas for external tools.",
    "scripts": "Executable automation routines, tests, and environment recipes.",
    "subagents": "Specialized subagent roles, models, and delegation topologies.",
    "middleware": "Hooks, secret redaction, and input/output validation filters.",
}


def inspect_harness_slots(
    project_root: Path,
    active_task_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Report observed files and effective settings, without claiming runtime enforcement."""
    from autoharness import agents, config, recipes
    import os
    import sqlite3

    root = project_root.resolve()
    info = active_task_info or {}
    agent_info = info.get("agent")
    agent_name = agent_info.get("name") if isinstance(agent_info, dict) else agent_info
    if not agent_name:
        agent_name = agents.detect()
    adapter = agents.AGENTS.get(str(agent_name)) if agent_name else None
    skills_dir = adapter.skills_path(root) if adapter else root / ".agents" / "skills"
    installed = sorted(p.parent.name for p in skills_dir.glob("*/SKILL.md"))
    settings = {}
    errors = []
    for key in config.SETTINGS:
        try:
            value, source = config.resolve(root, key)
            settings[key] = {"value": value, "source": source}
        except (ValueError, OSError, TypeError) as exc:
            errors.append(f"{key}: {exc}")

    mem_db = root / ".autoharness" / "memory.db"
    mem_count = None
    mem_error = None
    if mem_db.is_file():
        try:
            con = sqlite3.connect(mem_db.as_uri() + "?mode=ro", uri=True)
            try:
                mem_count = con.execute("SELECT count(*) FROM memory_docs").fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error as exc:
            mem_error = str(exc)
    recipe_dir = recipes.home() / "recipes"
    # Hooks live in agent settings, not in a fictitious .autoharness/hooks directory.
    candidates = [root / ".claude" / "settings.json", root / ".claude" / "settings.local.json",
                  Path.home() / ".claude" / "settings.json", root / ".agents" / "hooks.json",
                  root / ".zcode" / "config.json", Path.home() / ".zcode" / "cli" / "setting.json",
                  Path(os.environ.get("KIMI_CODE_HOME", Path.home() / ".kimi-code")) / "config.toml",
                  Path.home() / ".gemini" / "config" / "hooks.json"]
    hook_sources = []
    for path in candidates:
        if not path.is_file():
            continue
        try:
            if path.suffix == ".toml":
                import tomllib
                data = tomllib.loads(path.read_text("utf-8"))
            else:
                data = json.loads(path.read_text("utf-8-sig"))
            if isinstance(data, dict) and "hooks" in data:
                hook_sources.append({"path": str(path), "configured": bool(data["hooks"])})
        except (ValueError, OSError) as exc:
            hook_sources.append({"path": str(path), "error": str(exc)})
    slots_data = {
        "system_prompt": {"agent": agent_name, "mode": info.get("mode"),
                          "prompt_status": "unavailable: agent prompt is not exposed"},
        "guardrails": {"settings": settings, "errors": errors, "enforcement_status": "unknown"},
        "memory": {"backend": "sqlite_fts5_bm25", "db_path": str(mem_db) if mem_db.is_file() else None,
                   "indexed_documents": mem_count, "error": mem_error},
        "skills": {"skills_directory": str(skills_dir), "total_skills": len(installed),
                   "installed": installed},
        "tool_guidance": {"mcp_config_path": str(adapter.mcp_path(root)) if adapter else None,
                          "gateway_config_path": str(root / ".autoharness" / "gateway.json"),
                          "guidance_status": "unavailable: agent instructions are not exposed"},
        "scripts": {"recipes_directory": str(recipe_dir),
                    "available_recipes": sorted(p.name for p in recipe_dir.glob("*.json"))},
        "subagents": {"topology_status": "unavailable: runtime delegation is not exposed"},
        "middleware": {"hook_sources": hook_sources, "enforcement_status": "unknown"},
    }
    return {"slots_version": "harness2-8slot-v1", "read_only": True,
            "root": str(root).replace("\\", "/"), "slots": slots_data}


def export_harness_slots(
    project_root: Path,
    active_task_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export harness slots configuration into a structured serializable dictionary."""
    return inspect_harness_slots(project_root, active_task_info)


def diff_harness_slots(
    base_slots: dict[str, Any],
    head_slots: dict[str, Any],
) -> dict[str, Any]:
    """Compute structural semantic diff between two harness configurations across 8 slots."""
    b_slots = base_slots.get("slots", {})
    h_slots = head_slots.get("slots", {})

    slot_diffs: dict[str, Any] = {}
    changed_slots: list[str] = []

    for slot in CANONICAL_SLOTS:
        b_val = b_slots.get(slot)
        h_val = h_slots.get(slot)
        if b_val != h_val:
            changed_slots.append(slot)
            slot_diffs[slot] = {
                "base": b_val,
                "head": h_val,
            }

    return {
        "changed_slots_count": len(changed_slots),
        "changed_slots": changed_slots,
        "diffs": slot_diffs,
    }


def format_slots_report(slots_inspection: dict[str, Any]) -> str:
    """Format 8-slot harness scaffolding state into clean, human-readable Markdown."""
    slots = slots_inspection.get("slots", {})
    lines: list[str] = [
        "# 8-Slot Harness Scaffolding (Read-only Inventory)",
        "",
        "## Overview",
        f"- Architecture: 8 Canonical Modular Slots (Version: {slots_inspection.get('slots_version', 'v1')})",
        f"- Target Root: `{slots_inspection.get('root', '.')}`",
        "",
        "This is an inventory of observed configuration; exports do not apply runtime changes.",
        "## Slot Status",
    ]

    for slot_name in CANONICAL_SLOTS:
        data = slots.get(slot_name, {})
        desc = SLOT_DESCRIPTIONS.get(slot_name, "")
        lines.append(f"### {slot_name.upper()} (`{slot_name}`)")
        lines.append(f"*{desc}*")
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, list):
                    lines.append(f"- **{k}** ({len(v)}): {', '.join(str(x) for x in v[:6])}{'...' if len(v) > 6 else ''}")
                else:
                    lines.append(f"- **{k}**: `{v}`")
        else:
            lines.append(f"- State: `{data}`")
        lines.append("")

    return "\n".join(lines).strip()
