"""Run an independent reviewer headless and read-only: `critic --run claude|codex|agy|kimi`.

The author no longer passes the prompt on or saves the answer: autoharness starts a fresh agent process
with the prompt unchanged, in a mode that cannot edit the project, and keeps its answer as it came.
The reviewer's own sessions get AUTOHARNESS_REVIEWER set to the answer id of their prompt; while that id
waits for its answer, the autoharness hook neither gates nor prompts them.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from autoharness.env import HarnessError

AGENTS = ("cursor", "cursor-agent", "agy", "claude", "codex", "kimi", "agent")
DEFAULT_TIMEOUT = 1200
ENV_FLAG = "AUTOHARNESS_REVIEWER"
# the only tools that exist for it: allow rules in the user's settings cannot add a shell or an editor back.
# The diff it judges is an evidence file, so it needs no git
CLAUDE_TOOLS = ["Read", "Grep", "Glob"]
# variables of the author's session that would make the reviewer look like it, or refuse to start inside it
INHERITED = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_AGENT",
             "ANTIGRAVITY_CONVERSATION_ID", "CODEX_THREAD_ID", "CURSOR_AGENT", "CURSOR_CONVERSATION_ID", "CURSOR_REQUEST_ID", "CURSOR_SESSION_ID")


def resolve_executable(agent: str) -> str | None:
    if agent in ("cursor", "cursor-agent", "agent"):
        return shutil.which("cursor-agent") or shutil.which("agent") or shutil.which("cursor")
    return shutil.which(agent)


def available_agents() -> list[str]:
    """Agents installed on PATH that can be used with --run."""
    candidates = ("cursor", "agy", "claude", "codex", "kimi")
    return [a for a in candidates if resolve_executable(a)]


def available_run_hint() -> str:
    avail = available_agents()
    return "|".join(avail) if avail else "cursor|agy|claude|codex|kimi"


def select_reviewer_tier(kind: str, first_round: bool = False, final_arbiter: bool = False) -> str:
    """Select `fast` tier for lightweight vetting / initial block-in checks, `frontier` for final & arbitration."""
    if final_arbiter:
        return "frontier"
    if kind == "vet" or first_round:
        return "fast"
    return "frontier"


def resolve_reviewer_model(root: Path | None, tier: str) -> str | None:
    """Resolve configured model override for `fast` or `frontier` reviewer tier."""
    if root is None or tier not in ("fast", "frontier"):
        return None
    from autoharness import config
    key = "fast_reviewer_model" if tier == "fast" else "frontier_reviewer_model"
    try:
        val, _ = config.resolve(root, key)
        return val.strip() or None
    except (OSError, ValueError, HarnessError):
        return None


def command(agent: str, root: Path, prompt_file: Path, answer_file: Path,
            tier: str = "frontier") -> tuple[list[str], str | None]:
    """The argv for a read-only, non-interactive run of `agent`, and what to send on stdin."""
    exe = resolve_executable(agent)
    if not exe:
        raise HarnessError(f"`{agent}` is not on PATH: install it, or run the critic yourself with `autoharness critic`")
    prompt = prompt_file.read_text("utf-8")
    model = resolve_reviewer_model(root, tier)
    model_args = ["--model", model] if model else []
    if agent == "claude":
        return ([exe, "-p", *model_args, "--permission-mode", "default", "--no-session-persistence", "--strict-mcp-config",
                 "--tools", ",".join(CLAUDE_TOOLS), "--allowedTools", ",".join(CLAUDE_TOOLS)], prompt)
    if agent == "codex":
        return ([exe, "exec", *model_args, "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "-C", str(root),
                 "--output-last-message", str(answer_file), "-"], prompt)
    if agent == "agy":
        # agy reads its prompt from the command line only: point it at the file instead of passing pages of text
        return ([exe, "-p", f"Read the file {prompt_file} and do exactly what it says. Do not edit any file.",
                 *model_args, "--mode", "plan", "--sandbox", "--add-dir", str(root)], None)
    if agent in ("cursor", "cursor-agent", "agent"):
        return ([exe, "-p", f"Read the file {prompt_file} and do exactly what it says. Do not edit any file.",
                 *model_args, "--mode", "plan", "--trust", "--workspace", str(root)], None)
    if agent == "kimi":
        # -p cannot combine with --plan, so the read-only run is instruction-based; -p uses the auto
        # permission policy and static deny rules still apply
        return ([exe, "-p", f"Read the file {prompt_file} and do exactly what it says. Do not edit any file.",
                 *model_args], None)
    raise HarnessError(f"reviewer must be one of {', '.join(AGENTS)}")


# what a reviewer CLI says when it has no credentials: a session logged in by a token in its environment (a CI
# job, a container) need not hand it to the programs it starts
NOT_LOGGED_IN = re.compile(r"not logged in|/login|invalid api key|authentication|unauthorized|oauth token",
                           re.IGNORECASE)


def run(agent: str, root: Path, prompt_file: Path, answer_file: Path, timeout: float = DEFAULT_TIMEOUT,
        answer_id: str = "", tier: str = "frontier") -> str:
    """Run the reviewer and return its answer, also written to `answer_file`."""
    argv, stdin = command(agent, root, prompt_file, answer_file, tier=tier)
    env = {k: v for k, v in os.environ.items() if k not in INHERITED} | {ENV_FLAG: answer_id or "1"}
    try:
        proc = subprocess.run(argv, cwd=root, input=(stdin or "").encode("utf-8"), capture_output=True,
                              env=env, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise HarnessError(f"the {agent} reviewer did not answer within {timeout:.0f}s") from e
    stdout = proc.stdout.decode("utf-8", "replace").strip()
    if agent == "codex" and answer_file.is_file():
        stdout = answer_file.read_text("utf-8", errors="replace").strip() or stdout
    if proc.returncode != 0 or not stdout:
        err = proc.stderr.decode("utf-8", "replace").strip()[-600:] or stdout[-600:] or "no output"
        if NOT_LOGGED_IN.search(err):
            raise HarnessError(f"the {agent} reviewer is not logged in here ({err}): the session's own login did not "
                               f"reach the `{agent}` it started, as happens when a token in the environment is not "
                               "passed on to child processes")
        raise HarnessError(f"the {agent} reviewer failed (exit {proc.returncode}): {err}")
    answer_file.write_text(stdout + "\n", "utf-8")
    return stdout


def invoke_run(agent: str, root: Path, prompt_file: Path, answer_file: Path,
               timeout: float = DEFAULT_TIMEOUT, answer_id: str = "", tier: str = "frontier") -> str:
    """Invoke `run(...)`, passing `tier` when accepted by the target callable."""
    import inspect
    params = inspect.signature(run).parameters
    if "tier" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return run(agent, root, prompt_file, answer_file, timeout, answer_id, tier=tier)
    return run(agent, root, prompt_file, answer_file, timeout, answer_id)


def run_agent_prompt(agent: str, root: Path, prompt: str, timeout: int = 300) -> dict[str, Any]:
    """Run an agent CLI headlessly on a task prompt for drive/swarm execution."""
    import time
    start = time.monotonic()
    exe = resolve_executable(agent)
    if not exe:
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": f"`{agent}` is not on PATH",
            "duration": round(time.monotonic() - start, 3),
            "success": False,
            "cwd": str(root),
        }
    if agent == "claude":
        argv: list[str] = [exe, "-p", "--no-session-persistence"]
        stdin_bytes: bytes | None = prompt.encode("utf-8")
    elif agent == "codex":
        argv = [exe, "exec", "--full-auto", "--skip-git-repo-check", "-C", str(root), "-"]
        stdin_bytes = prompt.encode("utf-8")
    elif agent in ("agy", "cursor", "cursor-agent", "agent", "kimi"):
        argv = [exe, "-p", prompt]
        stdin_bytes = None
    else:
        return {
            "returncode": 1,
            "stdout": "",
            "stderr": f"Unsupported agent runner: {agent}",
            "duration": round(time.monotonic() - start, 3),
            "success": False,
            "cwd": str(root),
        }
    env = {k: v for k, v in os.environ.items() if k not in INHERITED}
    try:
        proc = subprocess.run(argv, cwd=root, input=stdin_bytes, capture_output=True, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {
            "returncode": -1,
            "stdout": "",
            "stderr": f"{agent} timed out after {timeout}s",
            "duration": round(time.monotonic() - start, 3),
            "success": False,
            "cwd": str(root),
        }
    stdout = proc.stdout.decode("utf-8", "replace")
    stderr = proc.stderr.decode("utf-8", "replace")
    return {
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "duration": round(time.monotonic() - start, 3),
        "success": proc.returncode == 0,
        "cwd": str(root),
    }


# --- Peer Review Challenge & Cross-Validation (Perplexity Multiagent Model) ----

FINDING_PATTERN = re.compile(
    r"(?:^|\n)\s*(?:[-*•]|\d+[.)])\s*(?:(?:FINDING|ISSUE|CONCERN|GAP|PROBLEM|CRITICISM|DEFECT):\s*)?(.*)",
    re.IGNORECASE,
)


def extract_critic_claims(review_text: str) -> list[str]:
    """Extract individual actionable criticism claims from reviewer text."""
    claims = []
    lines = review_text.splitlines()
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if any(kw in stripped.lower() for kw in ("finding", "issue", "missing", "contradict", "problem", "fails", "incomplete")):
            cleaned = re.sub(r"^[-*•\d.)\s]+", "", stripped).strip()
            if len(cleaned) >= 10:
                claims.append(cleaned)
    if not claims:
        for m in FINDING_PATTERN.finditer(review_text):
            txt = m.group(1).strip()
            if len(txt) >= 15:
                claims.append(txt)
    return claims[:10]


def create_peer_challenge(
    review_text: str,
    original_verdict: str = "missing",
    author_defense: str = "",
    code_evidence: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Create a structured peer challenge against a critic review with counter-evidence."""
    claims = extract_critic_claims(review_text)
    items = []
    for idx, claim in enumerate(claims, 1):
        items.append({
            "id": f"claim_{idx}",
            "critic_claim": claim,
            "author_defense": author_defense,
            "evidence_attached": list(code_evidence.keys()) if code_evidence else [],
        })

    return {
        "original_verdict": original_verdict,
        "review_summary": review_text[:300].strip(),
        "total_claims": len(items),
        "claims": items,
        "evidence": code_evidence or {},
        "status": "contested" if items else "accepted",
    }


def synthesize_peer_resolution(challenge: dict[str, Any]) -> dict[str, Any]:
    """Prepare manual review; text overlap cannot establish an independent verdict."""
    claims = challenge.get("claims", [])
    verdict = challenge.get("original_verdict", "missing")
    return {
        "resolution": "unresolved" if claims else "upheld",
        "original_verdict": verdict,
        "revised_verdict": verdict,
        "points_evaluated": 0,
        "points_overruled": 0,
        "points_upheld": 0,
        "points_unresolved": len(claims),
        "evaluations": [{
            "claim_id": item["id"],
            "outcome": "unresolved",
            "rationale": "Requires manual or independent reviewer assessment of the attached evidence.",
        } for item in claims],
        "rationale": "No independent verdict supplied; original critic verdict remains unchanged.",
    }


def format_peer_challenge_report(res: dict[str, Any]) -> str:
    """Format peer challenge synthesis into a Markdown review appendix."""
    lines = [
        f"### Peer Review Challenge Synthesis: `{res['resolution'].upper()}`",
        f"- **Original Verdict:** `{res['original_verdict']}` ➔ **Revised Verdict:** `{res['revised_verdict']}`",
        f"- **Scorecard:** {res['points_overruled']}/{res['points_evaluated']} claims overruled, {res['points_upheld']} upheld, {res.get('points_unresolved', 0)} unresolved",
        f"- **Rationale:** {res['rationale']}",
    ]
    if res.get("evaluations"):
        lines.append("\n#### Itemized Evaluations:")
        for ev in res["evaluations"]:
            icon = ev["outcome"].capitalize()
            lines.append(f"- **[{ev['claim_id']}] {icon}:** {ev['rationale']}")
    return "\n".join(lines)


def build_qa_handoff_packet(
    component: str,
    artifacts: list[str],
    verification_passed: bool,
    inputs_digest: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Build a standardized QA handoff packet from implementer to critic (Koujou/itv-calidad)."""
    return {
        "component": component,
        "artifacts": list(artifacts),
        "verification_passed": bool(verification_passed),
        "inputs_digest": inputs_digest,
        "ready_for_critic": bool(verification_passed and artifacts),
        "notes": notes,
    }
