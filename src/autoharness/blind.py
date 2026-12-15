"""Paired evaluation with separate, trusted JSON adapters. No shared working directory."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

from autoharness.env import HarnessError

STAGES = ("planning", "execution", "retry", "review")


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


MAX_BYTES = 1_048_576
MAX_CASES = 256


def _read(path: Path) -> bytes:
    with path.open("rb") as stream:
        return _bounded(stream.read(MAX_BYTES + 1))


def _bounded(data: bytes) -> bytes:
    if len(data) > MAX_BYTES:
        raise HarnessError("blind evaluation exceeds 1 MiB per file or message")
    return data


def _parse(data: bytes):
    try:
        parsed = json.loads(_bounded(data))
        pending = [(parsed, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > 64:
                raise HarnessError("blind evaluation JSON is too deeply nested")
            if isinstance(value, (list, dict)):
                children = value.values() if isinstance(value, dict) else value
                pending.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))
        return parsed
    except RecursionError as exc:
        raise HarnessError("blind evaluation JSON is too deeply nested") from exc


def _invoke(script: bytes, payload: dict, timeout: float) -> dict:
    with tempfile.TemporaryDirectory() as work, tempfile.TemporaryFile() as stdin:
        Path(work, "adapter.py").write_bytes(script)
        try:
            request = json.dumps(payload, allow_nan=False).encode()
        except RecursionError as exc:
            raise HarnessError("blind evaluation JSON is too deeply nested") from exc
        stdin.write(_bounded(request))
        stdin.seek(0)
        with tempfile.TemporaryFile() as stdout:
            try:
                proc = subprocess.run(
                    [sys.executable, "-I", "-X", "utf8", "adapter.py"],
                    cwd=work,
                    timeout=timeout,
                    stdin=stdin,
                    stdout=stdout,
                    stderr=subprocess.DEVNULL,
                )
            except subprocess.TimeoutExpired as exc:
                raise HarnessError("blind adapter timed out") from exc
            if proc.returncode:
                raise HarnessError(f"blind adapter exited {proc.returncode}")
            stdout.seek(0)
            value = _parse(stdout.read(MAX_BYTES + 1))
        if not isinstance(value, dict):
            raise HarnessError("expected an adapter JSON object")
        return value


def _usage(data: dict) -> dict:
    stages = data.get("stages", {})
    if not isinstance(stages, dict) or set(stages) - set(STAGES):
        raise HarnessError("invalid stages")
    totals: dict = {}
    for key in ("tokens", "cost"):
        values = []
        for record in [data, *stages.values()]:
            if not isinstance(record, dict):
                raise HarnessError("expected a stage object")
            v = record.get(key)
            if v is not None and (
                type(v) not in (int, float)
                or v < 0
                or not math.isfinite(v)
                or (key == "tokens" and type(v) is not int)
            ):
                raise HarnessError(f"invalid {key}")
            values.append(v)
        total = values[0]
        if stages:
            calculated = sum(v for v in values[1:] if v is not None)
            complete = None not in values[1:]
            if total is not None and (complete or calculated > total):
                equal = calculated == total if key == "tokens" else math.isclose(calculated, total)
                if not equal:
                    raise HarnessError(f"inconsistent stage {key}")
            if complete:
                total = calculated
        totals[key] = total
    totals["stages"] = {
        name: {k: entry.get(k) for k in ("tokens", "cost")}
        for name, entry in stages.items()
    }
    return totals


def paired(
    project,
    dataset: Path,
    baseline: Path,
    harness: Path,
    judge: Path,
    model: str,
    timeout: float = 300,
    budget: int | None = None,
    simulation: bool = False,
) -> dict:
    from autoharness.evals import record
    from autoharness.secrets import redact_secrets

    if (
        not model.strip()
        or not math.isfinite(timeout)
        or timeout <= 0
        or (budget is not None and budget < 1)
    ):
        raise HarnessError("expected model, positive timeout and positive budget")
    scripts = [_read(p) for p in (baseline, harness, judge)]
    if scripts[2] in scripts[:2]:
        raise HarnessError("judge must be separate from both generators")
    lines = [line for line in _read(dataset).splitlines() if line.strip()]
    if len(lines) > MAX_CASES:
        raise HarnessError("blind evaluation allows at most 256 cases per batch")
    cases = [_parse(line) for line in lines]
    names: set[str] = set()
    rows = []
    for case in cases:
        if (
            not isinstance(case, dict)
            or not isinstance(case.get("case"), str)
            or not case["case"].strip()
        ):
            raise HarnessError("case name is required")
        name = case["case"].strip()
        if (
            name in names
            or "input" not in case
            or not isinstance(case.get("rubric"), dict)
            or not case["rubric"]
        ):
            raise HarnessError("each case needs a unique name, input and rubric")
        names.add(name)
        labels = ["A", "B"] if secrets.randbelow(2) else ["B", "A"]
        packet = {"input": case["input"], "rubric": case["rubric"], "answers": {}}
        measurements = []
        for label, script in zip(labels, scripts[:2]):
            start = time.monotonic()
            result = _invoke(script, {"input": case["input"]}, timeout)
            if not isinstance(result.get("output"), str):
                raise HarnessError("generator must return a text output")
            packet["answers"][label] = result["output"]
            measurements.append((_usage(result), time.monotonic() - start))
        # Never disclose the random mapping through JSON insertion order.
        packet["answers"] = dict(sorted(packet["answers"].items()))
        verdict = _invoke(scripts[2], packet, timeout)
        judge_usage = _usage(verdict)
        pair_id = secrets.token_hex(16)
        cohort = _digest(
            [
                name,
                case["input"],
                case["rubric"],
                model,
                budget,
                [hashlib.sha256(script).hexdigest() for script in scripts],
            ]
        )
        for label, variant, (usage, seconds) in zip(
            labels, ("baseline", "harness"), measurements
        ):
            grade = verdict.get(label)
            if (
                not isinstance(grade, dict)
                or not isinstance(grade.get("passed"), bool)
                or not isinstance(grade.get("criteria"), dict)
                or not grade["criteria"]
                or not all(isinstance(v, bool) for v in grade["criteria"].values())
                or grade["passed"] != all(grade["criteria"].values())
                or (not grade["passed"] and not str(grade.get("defect") or "").strip())
            ):
                raise HarnessError(
                    "judge must return consistent boolean criteria and a defect for failures"
                )
            if set(grade["criteria"]) != set(case["rubric"]):
                raise HarnessError("judge must score every rubric key")
            # Split the shared judging expense exactly once across both arms.
            share = {}
            for metric in ("tokens", "cost"):
                amount = judge_usage[metric]
                if amount is not None:
                    half = amount // 2 if metric == "tokens" else amount / 2
                    share[metric] = half if variant == "baseline" else amount - half
                    if usage[metric] is not None:
                        usage[metric] += share[metric]
            meta = {
                "judge_share": share,
                "assessment": "simulation" if simulation else "blind",
                "model": model,
                "pair_id": pair_id,
                "cohort": cohort,
                "criteria": grade["criteria"],
                "answer_sha256": _digest(packet["answers"][label]),
                "defect": redact_secrets(str(grade.get("defect") or ""))[:1000],
                "stages": usage["stages"],
                "budget_warning": budget is not None
                and usage["tokens"] is not None
                and usage["tokens"] >= budget,
            }
            rows.append((name, variant, grade["passed"], seconds, usage, meta))
    if not rows:
        raise HarnessError("empty dataset")
    saved = [
        record(
            project,
            name,
            variant,
            "yes" if passed else "no",
            seconds,
            usage["tokens"],
            usage["cost"],
            assessment_data=meta,
        )
        for name, variant, passed, seconds, usage, meta in rows
    ]
    return {"status": "ok", "recorded": len(saved), "runs": saved}


def efficiency(rows: list[dict]) -> dict:
    paired: dict[tuple, list] = {}
    for row in rows:
        if (
            row.get("assessment") == "blind"
            and row.get("pair_id")
            and row.get("cohort")
        ):
            group = (row["case"], row["cohort"], row["pair_id"])
            paired.setdefault(group, []).append(row)
    eligible = [
        r
        for pair in paired.values()
        if len(pair) == 2 and len({x["variant"] for x in pair}) == 2
        for r in pair
    ]
    cohorts: dict[str, list[dict]] = {}
    for row in eligible:
        cohorts.setdefault(row["cohort"], []).append(row)
    report: dict = {
        "excluded": len(rows) - len(eligible),
        "pairs": len(eligible) // 2,
        "groups": [
            {
                "cohort": cohort,
                "model": entries[0].get("model"),
                "case": entries[0]["case"],
                **_summary(entries),
            }
            for cohort, entries in cohorts.items()
        ],
    }
    if len(cohorts) <= 1:
        report.update(_summary(eligible))
    return report


def _summary(eligible: list[dict]) -> dict:
    report: dict = {"pairs": len(eligible) // 2}
    for variant in ("baseline", "harness"):
        subset = [r for r in eligible if r["variant"] == variant]
        passed = sum(r["passed"] for r in subset)
        metrics: dict = {"runs": len(subset), "passed": passed}
        for key in ("tokens", "cost"):
            values = [r[key] for r in subset if r.get(key) is not None]
            reason = (
                "incomplete"
                if len(values) != len(subset)
                else ("no_success" if not passed else None)
            )
            metrics[key] = {
                "coverage": len(values),
                "per_success": None if reason else sum(values) / passed,
                "reason": reason,
            }
        metrics["budget_warnings"] = sum(bool(r.get("budget_warning")) for r in subset)
        metrics["stages"] = {}
        for stage in STAGES:
            entries = [
                r["stages"][stage] for r in subset if stage in r.get("stages", {})
            ]
            if entries:
                metrics["stages"][stage] = {
                    key: {
                        "coverage": len(values),
                        "total": sum(values) if len(values) == len(subset) else None,
                    }
                    for key in ("tokens", "cost")
                    for values in [[e[key] for e in entries if e.get(key) is not None]]
                }
        report[variant] = metrics
    base = report["baseline"]["passed"]
    gain = report["harness"]["passed"] - base
    report["percentage_points"] = 100 * gain / report["pairs"] if eligible else None
    report["relative_percent"] = 100 * gain / base if base else None
    return report
