"""Continuous Autonomy Self-Driving Loop (autoharness drive).

Pure Python standard library implementation (zero runtime dependencies).
Provides:
  - Outer control loop over open backlog items in .autoharness/followups.json.
  - Priority queue scheduling with configurable iteration budgets (max_tasks).
  - Regression sentinel: pre-flight and post-flight test suite verification.
  - Automatic safety rollback from captured file snapshots on test failures or errors.
  - Crash-proof state persistence in .autoharness/drive_state.json.
  - Integration with AutoHarness CLI and Gateway MCP server.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from autoharness.env import HarnessError

DRIVE_STATE_FILE = "drive_state.json"


def get_drive_state_path(project_root: Path) -> Path:
    return project_root / ".autoharness" / DRIVE_STATE_FILE


def load_drive_state(project_root: Path) -> dict[str, Any]:
    state_path = get_drive_state_path(project_root)
    if not state_path.exists():
        return {
            "status": "idle",
            "session_id": None,
            "started_at": None,
            "updated_at": None,
            "max_tasks": 0,
            "current_task": None,
            "completed": [],
            "failed": [],
        }
    try:
        return json.loads(state_path.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        return {
            "status": "idle",
            "session_id": None,
            "started_at": None,
            "updated_at": None,
            "max_tasks": 0,
            "current_task": None,
            "completed": [],
            "failed": [],
        }


def save_drive_state(project_root: Path, state: dict[str, Any]) -> None:
    state_path = get_drive_state_path(project_root)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.time()
    tmp_path = state_path.with_name(f".tmp_{state_path.name}")
    try:
        tmp_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", "utf-8")
        tmp_path.replace(state_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def get_drive_queue(project_root: Path) -> list[dict[str, Any]]:
    """Get list of open followups ordered by ID."""
    from autoharness.env import Project
    from autoharness import followups
    proj = Project(project_root)
    items = followups.listing(proj, everything=False)
    # Sort by ID ascending (chronological FIFO backlog)
    return sorted(items, key=lambda x: x.get("id", 0))


def classify_test_failure(output: str) -> dict[str, Any]:
    """Classify whether a test suite failure is a broken test harness vs real assertion failure.

    Distinguishes:
      - harness_syntax: SyntaxError in test or harness files.
      - harness_collection: CollectionError, ModuleNotFoundError, ImportError in test setup.
      - harness_fixture: Missing or failing pytest fixture.
      - harness_internal: Pytest internal error or crash.
      - assertion_failure: Legitimate business logic / test assertion failure.
      - timeout: Execution timed out.
      - unknown: Unclassified failure.
    """
    out_lower = output.lower()

    if "syntaxerror:" in out_lower:
        match = re.search(r"SyntaxError:\s*([^\n]+)", output)
        detail = match.group(0) if match else "SyntaxError in test or harness code"
        return {
            "is_harness_fault": True,
            "fault_type": "harness_syntax",
            "summary": detail,
        }

    if "fixture" in out_lower and ("not found" in out_lower or "fixture lookup error" in out_lower):
        match = re.search(r"fixture '[^']+' not found", output, re.IGNORECASE)
        detail = match.group(0) if match else "Pytest fixture resolution error"
        return {
            "is_harness_fault": True,
            "fault_type": "harness_fixture",
            "summary": detail,
        }

    if "error collecting" in out_lower or "collectionerror" in out_lower or ("modulenotfounderror:" in out_lower and "tests" in out_lower):
        match = re.search(r"(?:ModuleNotFoundError|ImportError):\s*([^\n]+)", output)
        detail = match.group(0) if match else "Test collection or import failure"
        return {
            "is_harness_fault": True,
            "fault_type": "harness_collection",
            "summary": detail,
        }

    if "internalerror>" in out_lower:
        return {
            "is_harness_fault": True,
            "fault_type": "harness_internal",
            "summary": "Internal test runner failure (INTERNALERROR)",
        }

    if "timed out after" in out_lower:
        return {
            "is_harness_fault": False,
            "fault_type": "timeout",
            "summary": "Test run timed out",
        }

    if "assert" in out_lower or "assertionerror" in out_lower or "failed:" in out_lower or "fail" in out_lower:
        match = re.search(r"(?:AssertionError:\s*[^\n]+|E\s+assert\s+[^\n]+)", output)
        detail = match.group(0) if match else "Assertion failure in test execution"
        return {
            "is_harness_fault": False,
            "fault_type": "assertion_failure",
            "summary": detail,
        }

    return {
        "is_harness_fault": False,
        "fault_type": "unknown",
        "summary": "Unknown test execution failure",
    }


class SentinelResult(tuple):
    """Result tuple of regression sentinel verification: (passed, output).

    Extends standard 2-tuple for full backward compatibility while providing
    structured classification of broken test harness vs assertion failures.
    """
    passed: bool
    output: str
    classification: dict[str, Any]

    def __new__(cls, passed: bool, output: str, classification: dict[str, Any] | None = None):
        cls_dict = classification if classification is not None else classify_test_failure(output)
        obj = super().__new__(cls, (passed, output))
        obj.passed = passed
        obj.output = output
        obj.classification = cls_dict
        return obj


def run_regression_sentinel(
    project_root: Path,
    test_command: str = "pytest",
    timeout: int = 60,
) -> SentinelResult:
    """Execute regression test command and return SentinelResult (passed, output)."""
    try:
        res = subprocess.run(
            test_command,
            shell=True,
            cwd=project_root,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
        passed = (res.returncode == 0)
        output = ((res.stdout or "") + (res.stderr or "")).strip()
        classification = classify_test_failure(output) if not passed else {
            "is_harness_fault": False,
            "fault_type": "none",
            "summary": "All tests passed",
        }
        return SentinelResult(passed, output, classification)
    except subprocess.TimeoutExpired:
        msg = f"Regression test timed out after {timeout}s"
        return SentinelResult(False, msg, {"is_harness_fault": False, "fault_type": "timeout", "summary": msg})
    except (subprocess.SubprocessError, OSError) as e:
        msg = f"Regression test execution error: {e}"
        return SentinelResult(False, msg, {"is_harness_fault": True, "fault_type": "harness_execution", "summary": msg})


def rollback_changes(project_root: Path, snapshot_id: str | None = None) -> tuple[bool, str]:
    """Restore only a captured baseline, preserving pre-existing user changes."""
    from autoharness import sentinel
    try:
        result = sentinel.rollback_to_snapshot(project_root, snapshot_id)
        return result["status"] == "ok", json.dumps(result, ensure_ascii=False)
    except (OSError, ValueError, HarnessError) as exc:
        return False, f"Rollback failed: {exc}"


def default_backlog_executor(item: dict[str, Any], project_root: Path) -> tuple[bool, str]:
    """Fail closed until the caller supplies a real task executor."""
    return False, "No backlog executor configured; supply task_executor with a real agent or command."


def make_agent_executor(agent: str, project_root: Path) -> Callable[[dict[str, Any]], tuple[bool, str]]:
    """Build a backlog executor backed by a headless CLI agent from reviewers.run_agent_prompt."""
    from autoharness import reviewers

    def _run(item: dict[str, Any]) -> tuple[bool, str]:
        prompt = (
            f"Resolve followup #{item.get('id', '?')}: {item.get('title', '')}\n"
            f"Details: {item.get('reason') or item.get('note') or ''}"
        ).strip()
        res = reviewers.run_agent_prompt(agent, project_root, prompt)
        msg = res.get("stdout", "").strip() or res.get("stderr", "").strip()
        return bool(res.get("success")), msg

    return _run


def run_drive_loop(
    project_root: Path,
    max_tasks: int = 3,
    dry_run: bool = False,
    followup_id: int | None = None,
    test_command: str | None = None,
    task_executor: Callable[[dict[str, Any]], tuple[bool, str]] | None = None,
    agent: str | None = None,
) -> dict[str, Any]:
    """Execute the autonomous self-driving backlog resolution loop."""
    queue = get_drive_queue(project_root)
    if followup_id is not None:
        queue = [item for item in queue if item.get("id") == followup_id]

    if not queue:
        return {
            "status": "idle",
            "message": "No open followups to resolve.",
            "processed": 0,
            "completed": [],
            "failed": [],
        }

    # Limit by safety budget
    targets = queue[:max_tasks]

    if dry_run:
        return {
            "status": "dry_run",
            "message": f"Dry-run plan for {len(targets)} followup(s).",
            "max_tasks": max_tasks,
            "planned_tasks": targets,
        }

    # Pre-flight regression sentinel: verify clean baseline before modifying code
    if test_command:
        pre_ok, pre_log = run_regression_sentinel(project_root, test_command)
        if not pre_ok:
            return {
                "status": "error",
                "error": f"Pre-flight regression sentinel failed before drive start: {pre_log}",
                "processed": 0,
                "completed": [],
                "failed": [],
            }

    session_id = f"drive_{int(time.time())}"
    state = load_drive_state(project_root)
    state["session_id"] = session_id
    state["status"] = "running"
    state["started_at"] = time.time()
    state["max_tasks"] = max_tasks
    save_drive_state(project_root, state)

    from autoharness.env import Project
    from autoharness import followups
    proj = Project(project_root)
    if task_executor is None and agent:
        task_executor = make_agent_executor(agent, project_root)

    processed_count = 0
    completed_items: list[dict[str, Any]] = []
    failed_items: list[dict[str, Any]] = []

    for item in targets:
        fid = item.get("id")
        ftext = item.get("text", "")
        state["current_task"] = item
        save_drive_state(project_root, state)

        from autoharness import sentinel
        baseline = sentinel.capture_snapshot(project_root, label=f"drive-{fid}")

        # 1. Execute task
        task_passed = False
        task_log = ""
        if task_executor is not None:
            try:
                task_passed, task_log = task_executor(item)
            except Exception as e:
                task_passed = False
                task_log = f"Executor exception: {e}"
        else:
            try:
                task_passed, task_log = default_backlog_executor(item, project_root)
            except Exception as e:
                task_passed = False
                task_log = f"Default executor exception: {e}"

        if task_passed and sentinel.compute_tree_state(project_root) == baseline["tree_state"]:
            task_passed = False
            task_log = "Executor produced no workspace changes; followup remains open."
        if task_passed and not test_command:
            task_passed = False
            task_log = "A test_command is required before a followup can be closed."

        # 2. Sentinel post-flight regression verification
        regression_passed = True
        regression_log = ""
        if task_passed and test_command:
            regression_passed, regression_log = run_regression_sentinel(project_root, test_command)

        if task_passed and regression_passed and fid is not None:
            # Task succeeded and passed regression checks
            try:
                followups.close(
                    proj,
                    item_id=int(fid),
                    note=f"Resolved autonomously by drive session {session_id}",
                    task_id=session_id,
                )
            except (HarnessError, KeyError, ValueError) as e:
                rollback_ok, rollback_msg = rollback_changes(project_root, baseline["id"])
                record = {
                    "id": fid,
                    "text": ftext,
                    "status": "failed",
                    "reason": f"Failed to close followup: {e}",
                    "rollback": rollback_ok,
                    "rollback_msg": rollback_msg,
                    "failed_at": time.time(),
                }
                failed_items.append(record)
                state["failed"].append(record)
                state["current_task"] = None
                save_drive_state(project_root, state)
                continue

            record = {
                "id": fid,
                "text": ftext,
                "status": "done",
                "log": task_log,
                "resolved_at": time.time(),
            }
            completed_items.append(record)
            state["completed"].append(record)
            processed_count += 1
        else:
            # Failure detected: trigger rollback
            rollback_ok, rollback_msg = rollback_changes(project_root, baseline["id"])
            fail_reason = task_log if not task_passed else f"Regression check failed: {regression_log}"
            classification = getattr(regression_passed, "classification", {})
            if not classification and isinstance(regression_log, str):
                classification = classify_test_failure(regression_log)
            if classification.get("is_harness_fault"):
                fail_reason = f"Broken test harness detected [{classification.get('fault_type')}]: {classification.get('summary')}"

            record = {
                "id": fid,
                "text": ftext,
                "status": "failed",
                "reason": fail_reason,
                "fault_type": classification.get("fault_type", "unknown"),
                "is_harness_fault": classification.get("is_harness_fault", False),
                "rollback": rollback_ok,
                "rollback_msg": rollback_msg,
                "failed_at": time.time(),
            }
            failed_items.append(record)
            state["failed"].append(record)

        state["current_task"] = None
        save_drive_state(project_root, state)

        # Record durable SQLite checkpoint for step recovery
        try:
            cp_store = CheckpointStore(project_root)
            cp_store.record_checkpoint(
                session_id=session_id,
                step_id=str(fid),
                status="done" if (task_passed and regression_passed) else "failed",
                metric_score=1.0 if (task_passed and regression_passed) else 0.0,
                metadata={"text": ftext[:120]},
            )
        except (sqlite3.Error, ValueError, OSError) as cp_err:
            state.setdefault("checkpoint_errors", []).append(str(cp_err))

    state["status"] = "completed"
    save_drive_state(project_root, state)

    return {
        "status": "completed",
        "session_id": session_id,
        "processed": processed_count,
        "completed": completed_items,
        "failed": failed_items,
        "remaining_queue_length": len(get_drive_queue(project_root)),
    }


# --- Durable SQLite Checkpoint State Machine (LoopX pattern) ---


VALID_CHECKPOINT_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "hibernated", "done", "failed"},
    "running": {"hibernated", "done", "failed"},
    "hibernated": {"running", "done", "failed"},
    "done": {"running"},
    "failed": {"running", "hibernated"},
}


class CheckpointStore:
    """Zero-dependency SQLite checkpoint store for durable long-horizon drive/refinement loops."""

    def __init__(self, project_root: Path):
        self.db_path = project_root / ".autoharness" / "drive_checkpoints.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS checkpoints (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        session_id TEXT NOT NULL,
                        step_id TEXT NOT NULL,
                        status TEXT NOT NULL,
                        metric_score REAL,
                        metadata_json TEXT,
                        created_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_checkpoints_session ON checkpoints(session_id, id)"
                )

    def record_checkpoint(
        self,
        session_id: str,
        step_id: str,
        status: str,
        metric_score: float | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> int:
        if status not in VALID_CHECKPOINT_TRANSITIONS:
            raise ValueError(f"Invalid checkpoint status: {status}")
        with closing(self._connect()) as conn:
            with conn:
                prev = conn.execute(
                    "SELECT status FROM checkpoints WHERE session_id = ? AND step_id = ? ORDER BY id DESC LIMIT 1",
                    (session_id, step_id),
                ).fetchone()
                if prev is not None and status not in VALID_CHECKPOINT_TRANSITIONS.get(prev[0], set()):
                    raise ValueError(f"Invalid checkpoint transition for {step_id}: {prev[0]} -> {status}")
                cur = conn.execute(
                    """
                    INSERT INTO checkpoints (session_id, step_id, status, metric_score, metadata_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        step_id,
                        status,
                        metric_score,
                        json.dumps(metadata or {}, ensure_ascii=False),
                        time.time(),
                    ),
                )
                return int(cur.lastrowid or 0)

    def list_checkpoints(self, session_id: str) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, session_id, step_id, status, metric_score, metadata_json, created_at
                FROM checkpoints
                WHERE session_id = ?
                ORDER BY id ASC
                """,
                (session_id,),
            ).fetchall()
        return [
            {
                "id": r[0],
                "session_id": r[1],
                "step_id": r[2],
                "status": r[3],
                "metric_score": r[4],
                "metadata": json.loads(r[5] or "{}"),
                "created_at": r[6],
            }
            for r in rows
        ]

    def get_latest_checkpoint(self, session_id: str) -> dict[str, Any] | None:
        items = self.list_checkpoints(session_id)
        return items[-1] if items else None

    def check_convergence_regression(
        self,
        session_id: str,
        new_score: float,
        tolerance: float = 0.02,
    ) -> dict[str, Any]:
        """Return whether new_score regresses below the best recorded checkpoint score."""
        scores = [
            cp["metric_score"]
            for cp in self.list_checkpoints(session_id)
            if cp["metric_score"] is not None
        ]
        if not scores:
            return {"regressed": False, "best_score": new_score, "delta": 0.0}
        best = max(scores)
        delta = round(new_score - best, 4)
        return {
            "regressed": new_score < (best - tolerance),
            "best_score": best,
            "delta": delta,
        }
