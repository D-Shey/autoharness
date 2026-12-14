"""Telemetry: execution tracking, session performance, and Swarm DAG metrics (inspired by Harnext Agent)."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

SKIP = {"status", "plan", "agents", "hook", "eval"}


def record(root: Path, task_id: str | None, command: str, exit_code: int, seconds: float) -> None:
    if not task_id or command in SKIP:
        return
    from autoharness import transactions

    path = root / ".autoharness" / "tasks" / task_id / "events.jsonl"
    if not path.parent.exists():
        return
    event = {
        "time": time.time(),
        "command": command,
        "exit_code": exit_code,
        "duration_seconds": round(max(0.0, seconds), 6),
    }
    with transactions.locked(root), path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, ensure_ascii=False) + "\n")


def swarm_telemetry(root: Path, plan_id: str | None = None) -> dict[str, Any]:
    """Compute Swarm DAG topological execution metrics and receipt stats."""
    swarm_dir = root / ".autoharness" / "swarm"
    if not swarm_dir.is_dir():
        return {"plans_count": 0, "total_tasks": 0, "dag_depth": 0}

    plan_files = list(swarm_dir.glob("plan-*.json"))
    if not plan_files:
        return {"plans_count": 0, "total_tasks": 0, "dag_depth": 0}

    target_file = None
    if plan_id:
        p = swarm_dir / f"plan-{plan_id}.json"
        if p.is_file():
            target_file = p
    if target_file is None:
        target_file = sorted(plan_files, key=lambda f: f.stat().st_mtime, reverse=True)[0]

    try:
        data = json.loads(target_file.read_text("utf-8"))
    except (OSError, ValueError):
        return {"plans_count": len(plan_files), "total_tasks": 0, "dag_depth": 0}

    tasks = data.get("tasks", [])
    completed = sum(1 for t in tasks if t.get("status") == "completed")
    failed = sum(1 for t in tasks if t.get("status") == "failed")
    with_receipt = sum(1 for t in tasks if t.get("receipt") is not None)

    # Compute topological depth of DAG
    task_map = {t["id"]: t for t in tasks if "id" in t}
    depth_cache: dict[str, int] = {}

    def get_depth(tid: str) -> int:
        if tid in depth_cache:
            return depth_cache[tid]
        t = task_map.get(tid)
        if not t or not t.get("dependencies"):
            depth_cache[tid] = 1
            return 1
        d = 1 + max(get_depth(dep) for dep in t["dependencies"] if dep in task_map)
        depth_cache[tid] = d
        return d

    max_depth = max((get_depth(tid) for tid in task_map), default=0)

    return {
        "plans_count": len(plan_files),
        "active_plan_id": data.get("id"),
        "total_tasks": len(tasks),
        "completed_tasks": completed,
        "failed_tasks": failed,
        "receipts_issued": with_receipt,
        "dag_depth": max_depth,
        "concurrency_limit": data.get("max_concurrency", 4),
        "worktree_isolation": bool(data.get("isolate_worktrees")),
        "lease_enforcement": bool(data.get("enforce_intent_leases")),
    }


def compute_harness_tax(root: Path, task_id: str) -> dict[str, Any]:
    """Compute Harness-Tax Scorecard: wall-clock span, CLI errors, memoization savings, and prompt token estimates."""
    task_dir = root / ".autoharness" / "tasks" / task_id
    events_path = task_dir / "events.jsonl"
    task_path = task_dir / "task.json"
    prompts_dir = task_dir / "prompts"

    wall_seconds = 0.0
    cli_calls = 0
    cli_errors = 0
    cli_seconds = 0.0
    if events_path.is_file():
        try:
            evs: list[dict[str, Any]] = []
            for ln in events_path.read_text("utf-8", errors="replace").splitlines():
                if not ln.strip():
                    continue
                try:
                    ev = json.loads(ln)
                    if isinstance(ev, dict):
                        evs.append(ev)
                except ValueError:
                    continue
            cli_calls = len(evs)
            cli_errors = sum(1 for e in evs if e.get("exit_code", 0) != 0)
            cli_seconds = round(sum(float(e.get("duration_seconds", 0.0)) for e in evs), 3)
            if len(evs) >= 2:
                wall_seconds = round(max(0.0, float(evs[-1]["time"]) - float(evs[0]["time"])), 2)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    verify_runs = 0
    memoized_runs = 0
    critic_rounds = 0
    if task_path.is_file():
        try:
            tdata = json.loads(task_path.read_text("utf-8"))
            runs_list = tdata.get("runs") or []
            verify_runs = len(runs_list)
            memoized_runs = sum(1 for r in runs_list if isinstance(r, dict) and r.get("memoized_from"))
            critic_rounds = sum(1 for r in (tdata.get("reviews") or []) if isinstance(r, dict) and r.get("by") == "critic")
        except (OSError, ValueError):
            pass

    prompt_bytes = 0
    if prompts_dir.is_dir():
        for pf in prompts_dir.glob("*.txt"):
            try:
                prompt_bytes += pf.stat().st_size
            except OSError:
                pass

    return {
        "wall_clock_seconds": wall_seconds,
        "cli_calls": cli_calls,
        "cli_errors": cli_errors,
        "cli_seconds": cli_seconds,
        "verify_runs": verify_runs,
        "memoized_runs": memoized_runs,
        "executed_runs": verify_runs - memoized_runs,
        "critic_rounds": critic_rounds,
        "est_prompt_tokens": prompt_bytes // 4,
    }


def summary(root: Path, task_id: str) -> dict[str, Any]:
    """Summary of CLI events, duration, error rates, and Harnext session telemetry."""
    path = root / ".autoharness" / "tasks" / task_id / "events.jsonl"
    if not path.exists():
        base: dict[str, Any] = {"cli_calls": 0, "cli_seconds": 0.0, "cli_errors": 0}
    else:
        events = [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]
        durations = [event["duration_seconds"] for event in events]
        total_sec = round(sum(durations), 6)
        base = {
            "cli_calls": len(events),
            "cli_seconds": total_sec,
            "cli_errors": sum(event["exit_code"] != 0 for event in events),
            "cli_avg_seconds": round(total_sec / len(events), 4) if events else 0.0,
            "cli_max_seconds": round(max(durations), 4) if durations else 0.0,
        }

    # Add Swarm DAG telemetry, Skill ROI, and Harness-Tax Scorecard
    base["swarm"] = swarm_telemetry(root)
    base["skill_roi"] = compute_skill_roi(root)
    base["harness_tax"] = compute_harness_tax(root, task_id)
    return base


# --- Skill ROI Telemetry (Chakshu pattern) ---


def compute_skill_roi(root: Path) -> dict[str, Any]:
    """Correlate installed/used skills with verification pass rates and critic findings across tasks."""
    tasks_dir = root / ".autoharness" / "tasks"
    if not tasks_dir.is_dir():
        return {"skills": {}, "total_tasks_scanned": 0}

    stats: dict[str, dict[str, Any]] = {}
    scanned = 0
    for task_dir in sorted(tasks_dir.iterdir()):
        if not task_dir.is_dir():
            continue
        task_json = task_dir / "task.json"
        if not task_json.is_file():
            continue
        try:
            tdata = json.loads(task_json.read_text("utf-8"))
        except (OSError, ValueError):
            continue

        scanned += 1
        used_skills: set[str] = set()
        lock_file = task_dir / "skills.lock.json"
        if lock_file.is_file():
            try:
                ldata = json.loads(lock_file.read_text("utf-8"))
                if isinstance(ldata, dict):
                    used_skills.update(ldata.keys())
                elif isinstance(ldata, list):
                    for item in ldata:
                        if isinstance(item, dict) and item.get("name"):
                            used_skills.add(str(item["name"]))
                        elif isinstance(item, str):
                            used_skills.add(item)
            except (OSError, ValueError):
                pass
        for s in tdata.get("planned_skills") or []:
            if isinstance(s, str) and s:
                used_skills.add(s)

        if not used_skills:
            continue

        runs = tdata.get("runs") or []
        passed = sum(1 for r in runs if isinstance(r, dict) and r.get("passed"))
        failed = sum(1 for r in runs if isinstance(r, dict) and r.get("passed") is False)
        reviews = tdata.get("reviews") or []
        critic_issues = sum(
            1 for rev in reviews
            if isinstance(rev, dict) and rev.get("worst") in ("minor", "major", "blocker")
        )

        for skill_name in used_skills:
            entry = stats.setdefault(
                skill_name,
                {"tasks_used": 0, "verify_passed": 0, "verify_failed": 0, "critic_issues": 0},
            )
            entry["tasks_used"] += 1
            entry["verify_passed"] += passed
            entry["verify_failed"] += failed
            entry["critic_issues"] += critic_issues

    for entry in stats.values():
        total_runs = entry["verify_passed"] + entry["verify_failed"]
        pass_rate = round(entry["verify_passed"] / total_runs, 4) if total_runs > 0 else 1.0
        entry["pass_rate"] = pass_rate
        if entry["tasks_used"] >= 2 and pass_rate < 0.6:
            entry["roi_verdict"] = "review_needed"
        elif total_runs > 0 and pass_rate >= 0.85 and entry["critic_issues"] == 0:
            entry["roi_verdict"] = "high"
        else:
            entry["roi_verdict"] = "neutral"

    return {"skills": stats, "total_tasks_scanned": scanned}
