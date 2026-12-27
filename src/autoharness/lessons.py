"""What a task's own record says it taught, and whether the skills and recipes saved earlier helped.

A task that went smoothly teaches little; one where a check failed before it passed, a part needed a
new approach, the critic sent the work back, or the user had to step in, holds know-how the next task
would pay for again. Teardown reads those signals from the task record and asks for them to be
written into a skill once, naming them, instead of a generic "save what you learned".

Saved skills and recipes are offered again to later tasks; `outcomes.json` next to the recipes keeps,
for each, how often it was offered, used, kept or removed, and whether the tasks that used it went
smoothly, so `init` shows that record and a skill that keeps being dropped stands out.

    .autoharness/tasks/<id>/user-messages.jsonl   what the user wrote while the task was active (the hook)
    ~/.autoharness/outcomes.json                   {"skill:<name>": {"offered": 3, "used": 2, ...}}
    ~/.autoharness/insights.json                   small conclusions, each with the tasks that confirmed it

A lesson too small for a skill of its own is an insight (`lesson add`): the same conclusion reached again in
another task is merged into it and its confidence (`confirmed`) grows; `init` shows the ones that bear on a
task, and once enough tasks confirmed one, teardown asks for it to be folded into a skill.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from autoharness import recipes, text
from autoharness.env import HarnessError, Task

USER_MESSAGES = "user-messages.jsonl"
MANY_ROUNDS = 4  # critic rounds from which the number of rounds is itself a lesson
EVENTS = ("offered", "used", "kept", "removed", "smooth", "friction")
# what the agent's harness delivers as a prompt of its own (a background command finished, a system reminder):
# nobody typed it, so it is neither a correction nor the user's word that `teardown --accepted` waits for
HARNESS_PROMPT = re.compile(
    r'\A\s*(?:<(?:task-notification|system-reminder|SYSTEM_MESSAGE)\b'
    r'|The following is a <SYSTEM_MESSAGE>'
    r'|Task id "[^"]+" finished with result:'
    r'|\[Message\]\s+timestamp=)'
)


def note_user_message(task: Task, prompt: str, started_by: str | None = None) -> None:
    """Record a message the user sent while the task was active: corrections and new input are lessons.
    Appended without the project lock: the hook has seconds, and a line per message cannot clash. The prompt
    that set the task is not one (some agents send it to the hook again on every step): neither the task text
    nor `started_by`, the prompt the session started with (the agent may have passed `init` other words).
    Nor is a notification the agent's harness sends as a prompt (HARNESS_PROMPT)."""
    if HARNESS_PROMPT.match(prompt) or prompt.strip() == str(task.info().get("task", "")).strip() or (
            started_by and prompt.strip()[:len(started_by.strip())] == started_by.strip()):
        return
    with (task.dir / USER_MESSAGES).open("a", encoding="utf-8") as f:
        f.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "text": prompt[:300]},
                           ensure_ascii=False) + "\n")


def user_messages(task: Task) -> list[dict]:
    path = task.dir / USER_MESSAGES
    if not path.is_file():
        return []
    out = []
    for line in path.read_text("utf-8", errors="replace").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def friction(task: Task) -> list[str]:
    """The signals in the task record that it taught something, one line each, most telling first."""
    info = task.info()
    out = []
    for part in dict.fromkeys(a["part"] for a in info.get("approaches", [])):
        steps = " -> ".join([next(a["was"] for a in info["approaches"] if a["part"] == part)]
                            + [a["now"] for a in info["approaches"] if a["part"] == part])
        out.append(f"\"{part}\" kept failing and needed a new approach: {steps}")
    out += [f"\"{lim['part']}\" was ruled out of reach: {lim['reason']}" for lim in info.get("limits", [])]
    out += [f"an arbiter's fix for \"{a['part']}\" {'worked' if a['checked']['passed'] else 'failed'}: {a['text']}"
            for a in info.get("arbitrations", []) if a.get("checked") and a.get("text")]
    by_check: dict[str, list[dict]] = {}
    for r in info.get("runs", []):
        by_check.setdefault(r.get("for") or r["command"], []).append(r)
    for check, items in by_check.items():
        failed = [r for r in items if not r["passed"]]
        what = f"the check for {check}" if items[-1].get("for") else f"`{check}`"
        if failed and items[-1]["passed"]:
            fc = failed[-1].get("failure_capture") or {}
            tail = (fc.get("stderr_tail") or "").splitlines()[-1:]
            hint = f" (last error: {tail[0][:100]})" if tail else ""
            out.append(f"{what} failed {len(failed)} time(s) before `{items[-1]['command']}` passed (run "
                       f"#{items[-1]['n']}){hint}: what fixed it?")
        elif failed:
            out.append(f"{what} still fails (run #{items[-1]['n']})")
    critics = [r for r in info.get("reviews", []) if r["by"] == "critic"]
    back = [r for r in critics if r.get("compared", {}).get("closer") == "earlier"]
    if back:
        out.append(f"compared blind, {len(back)} round(s) went backwards from an earlier result")
    if len(critics) >= MANY_ROUNDS:
        out.append(f"{len(critics)} critic rounds: {' -> '.join(r['worst'] for r in critics)}")
    said = user_messages(task)
    if said:
        out.append(f"the user stepped in {len(said)} time(s) during the task: "
                   + "; ".join(f"\"{m['text'][:120]}\"" for m in said[-3:]))
    return out


# --- what became of saved skills and recipes ---------------------------------------------------

def _path() -> Path:
    return recipes.home() / "outcomes.json"


def _load() -> dict:
    try:
        return json.loads(_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def bump(kind: str, name: str, *events: str) -> None:
    """Count `events` for a saved skill or recipe. Never fails the command it is called from."""
    data = _load()
    entry = data.setdefault(f"{kind}:{name}", {})
    for e in events:
        entry[e] = entry.get(e, 0) + 1
    try:
        _path().parent.mkdir(parents=True, exist_ok=True)
        _path().write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
    except OSError:
        pass


def record(kind: str, name: str) -> dict:
    """{"offered": n, ...} with a "note" when the record argues against reusing it."""
    entry = _load().get(f"{kind}:{name}", {})
    out = {e: entry.get(e, 0) for e in EVENTS if entry.get(e)}
    if entry.get("used", 0) >= 2 and entry.get("removed", 0) > entry.get("kept", 0):
        out["note"] = "removed in most tasks that used it: check why before relying on it"
    elif entry.get("used", 0) >= 2 and entry.get("friction", 0) == entry.get("used", 0):
        out["note"] = "every task that used it ran into trouble: check it is still right"
    return out


def settle(task: Task, kept_skills: list[str], lessons: list[str]) -> None:
    """At teardown: what became of each saved skill and recipe this task used."""
    outcome = "friction" if lessons else "smooth"
    for kind, name in task.info().get("library_used", []):
        if kind == "skill":
            bump(kind, name, "kept" if name in kept_skills else "removed", outcome)
        else:
            bump(kind, name, outcome)


def mark_used(task: Task | None, kind: str, name: str) -> None:
    """A saved skill or recipe taken into a task: counted once per task, settled at its teardown."""
    if task is not None:
        used = task.info().get("library_used", [])
        if [kind, name] in used:
            return
        task._update_info(library_used=used + [[kind, name]])
    bump(kind, name, "used")


# --- insights: small conclusions whose confidence grows with each task that confirms them ---------

INSIGHTS = "insights.json"
RIPE = 3          # tasks that confirmed an insight before it belongs in a skill
SHOWN = 5         # insights init shows for a task
MAX_LENGTH = 400  # an insight is a sentence or two; a procedure belongs in a skill


def _insights_path() -> Path:
    return recipes.home() / INSIGHTS


def insights() -> list[dict]:
    try:
        return json.loads(_insights_path().read_text("utf-8"))["items"]
    except (OSError, ValueError, KeyError):
        return []


def _save_insights(items: list[dict]) -> None:
    _insights_path().parent.mkdir(parents=True, exist_ok=True)
    _insights_path().write_text(json.dumps({"items": items}, indent=2, ensure_ascii=False) + "\n", "utf-8")


def _similar(a: str, b: str) -> bool:
    """The same conclusion in other words: most content words of the shorter one are in the other."""
    sa, sb = text.stems(a), text.stems(b)
    shared = len(sa & sb)
    return bool(sa and sb) and shared / min(len(sa), len(sb)) >= 0.6 and (shared >= 3 or sa == sb)


def add_insight(conclusion: str, task_id: str | None, project: str) -> tuple[dict, bool]:
    """Record a conclusion, or confirm the one it repeats: (the insight, whether it was merged into one)."""
    conclusion = " ".join(conclusion.split())
    if not conclusion:
        raise HarnessError("an insight needs its text: when X, do Y, because Z")
    if len(conclusion) > MAX_LENGTH:
        raise HarnessError(f"an insight is a sentence or two (at most {MAX_LENGTH} characters); steps and checks "
                           "belong in a skill: `autoharness skill new <name>`")
    items = insights()
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    found = next((i for i in items if _similar(i["text"], conclusion)), None)
    if found:
        if task_id and task_id in found["tasks"]:
            return found, True   # one task confirms a conclusion once
        found["confirmed"] += 1
        found["tasks"].append(task_id)
        found["projects"] = sorted(set(found["projects"]) | {project})
        found["last"] = now
        if conclusion != found["text"] and conclusion not in found.setdefault("variants", []):
            found["variants"] = (found["variants"] + [conclusion])[-3:]
        _save_insights(items)
        return found, True
    item = {"id": max((i["id"] for i in items), default=0) + 1, "text": conclusion, "confirmed": 1,
            "tasks": [task_id], "projects": [project], "first": now, "last": now}
    _save_insights(items + [item])
    return item, False


def fold(item_id: int, skill: str) -> dict:
    """The insight now lives in a skill: it is no longer offered on its own."""
    items = insights()
    found = next((i for i in items if i["id"] == item_id), None)
    if not found:
        raise HarnessError(f"no insight #{item_id}: `autoharness lesson list` shows them")
    found["skill"] = skill
    _save_insights(items)
    return found


def _insight_stems(item: dict) -> set[str]:
    res = text.stems(item.get("text", ""))
    for v in item.get("variants", []):
        res |= text.stems(v)
    return res


_GENERIC_STEMS = {
    "run", "test", "file", "task", "agent", "check", "code", "use", "work", "add", "fix", "set", "get", "make",
}


def relevant(task_text: str, project: str | None = None) -> list[dict]:
    """Insights not yet in a skill that share meaningful words with the task, preferring the same project."""
    words = text.stems(task_text)
    scored: list[tuple[tuple[bool, int, int], dict]] = []
    for i in insights():
        if i.get("skill"):
            continue
        shared = words & _insight_stems(i)
        if len(shared) < 2:
            continue
        if len(shared) == 2 and not (shared - _GENERIC_STEMS):
            continue
        same_project = bool(project) and project in (i.get("projects") or [])
        if project and not same_project:
            if not (i.get("confirmed", 0) >= 2 and len(shared) >= 3):
                continue
        scored.append(((same_project, i.get("confirmed", 0), len(shared)), i))
    scored.sort(key=lambda p: p[0], reverse=True)
    return [{"id": i["id"], "text": i["text"], "confirmed": i["confirmed"]} for _, i in scored[:SHOWN]]


def ripe() -> list[dict]:
    """Insights confirmed by enough tasks that they belong in a skill."""
    return [{"id": i["id"], "text": i["text"], "confirmed": i["confirmed"]}
            for i in insights() if i["confirmed"] >= RIPE and not i.get("skill")]


def extract_hindsight_lessons(task: Task) -> list[dict]:
    """Extract structured hindsight lessons from failed->passed run transitions (CARE-OPD)."""
    info = task.info()
    runs = info.get("runs", [])
    by_target: dict[str, list[dict]] = {}
    for r in runs:
        target = str(r.get("for") or "default")
        by_target.setdefault(target, []).append(r)

    extracted: list[dict] = []
    for target, group in by_target.items():
        failed = [r for r in group if not r.get("passed", False)]
        passed = [r for r in group if r.get("passed", False)]
        if not failed:
            continue
        last_fail = failed[-1]
        if passed and passed[-1].get("n", 0) > last_fail.get("n", 0):
            extracted.append({
                "kind": "failure_recovery",
                "component": target,
                "failed_runs": [r.get("n") for r in failed],
                "recovered_run": passed[-1].get("n"),
                "lesson": (
                    f"Component {target} failed {len(failed)} time(s) "
                    f"(last exit={last_fail.get('exit')}) before passing at run #{passed[-1].get('n')}."
                ),
            })
        elif not passed:
            extracted.append({
                "kind": "unresolved_failure",
                "component": target,
                "failed_runs": [r.get("n") for r in failed],
                "recovered_run": None,
                "lesson": f"Component {target} failed {len(failed)} time(s) without recovery.",
            })
    from autoharness.recovery import suggestions
    return extracted + suggestions(runs)


def skill_roi_recommendations(project_root: Path) -> dict:
    """Correlate Skill ROI telemetry with recorded lessons/outcomes (Chakshu integration)."""
    from autoharness import telemetry

    roi = telemetry.compute_skill_roi(project_root)
    skills = roi.get("skills", {})
    recorded_insights = insights()

    insights_by_skill: dict[str, int] = {}
    for ins in recorded_insights:
        sk = ins.get("skill")
        if sk:
            insights_by_skill[str(sk)] = insights_by_skill.get(str(sk), 0) + int(ins.get("confirmed", 0))

    recommendations: list[dict] = []
    for skill_name, stats in sorted(skills.items()):
        verdict = stats.get("roi_verdict", "neutral")
        short_name = skill_name.split(":", 1)[-1]
        confirmed_ins = insights_by_skill.get(skill_name, 0) + (
            insights_by_skill.get(short_name, 0) if short_name != skill_name else 0
        )
        if confirmed_ins == 0:
            for ins in recorded_insights:
                if not ins.get("skill") and short_name and short_name.lower() in str(ins.get("text", "")).lower():
                    confirmed_ins += int(ins.get("confirmed", 0))
        out_rec = record("skill", short_name) or record("skill", skill_name)
        friction_count = int(out_rec.get("friction", 0))
        removed_count = int(out_rec.get("removed", 0))
        kept_count = int(out_rec.get("kept", 0))
        stats["confirmed_insights"] = confirmed_ins
        stats["outcomes"] = out_rec

        has_outcome_warning = bool(out_rec.get("note")) or friction_count > kept_count or removed_count > kept_count
        if verdict == "review_needed" or has_outcome_warning:
            recommendations.append({
                "skill": skill_name,
                "action": "audit_or_refine",
                "pass_rate": stats.get("pass_rate", 0.0),
                "critic_issues": stats.get("critic_issues", 0),
                "confirmed_insights": confirmed_ins,
                "outcomes": out_rec,
                "reason": (
                    f"Skill {skill_name} has pass_rate={stats.get('pass_rate')} "
                    f"across {stats.get('tasks_used')} tasks (outcomes={out_rec})."
                ),
            })
        elif verdict == "high" or (confirmed_ins > 0 and not has_outcome_warning):
            recommendations.append({
                "skill": skill_name,
                "action": "keep_promoted",
                "pass_rate": stats.get("pass_rate", 1.0),
                "critic_issues": stats.get("critic_issues", 0),
                "confirmed_insights": confirmed_ins,
                "outcomes": out_rec,
                "reason": f"Skill {skill_name} shows high ROI (pass_rate={stats.get('pass_rate')}, confirmed_insights={confirmed_ins}).",
            })
    return {
        "total_tasks_scanned": roi.get("total_tasks_scanned", 0),
        "skills": skills,
        "recommendations": recommendations,
    }
