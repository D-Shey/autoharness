import pytest
import json
from pathlib import Path

from autoharness import blind, cli, evals
from autoharness.env import Project


def test_independent_comparison(tmp_path, monkeypatch, capsys):
    dataset = tmp_path / "cases.jsonl"
    dataset.write_text(
        json.dumps(
            {
                "case": "test",
                "input": "2+2",
                "rubric": {"answer": "4"},
                "expected_key_rule": "SECRET",
            }
        )
    )
    for name, answer in [("base", "INVALID_CONTROL_998"), ("harness", "4")]:
        (tmp_path / (name + ".py")).write_text(
            "import json,sys\nassert json.load(sys.stdin)=={'input':'2+2'}\n"
            f"print(json.dumps(dict(output='{answer}',passed=True,stages=dict(execution=dict(tokens=12)))))"
        )
    judge = tmp_path / "judge.py"
    judge.write_text("""import json,sys
item=json.load(sys.stdin)
assert set(item)=={'input','rubric','answers'} and list(item['answers'])==['A','B']
def grade(value):
    ok=value==item['rubric']['answer']
    return dict(passed=ok,criteria={'answer':ok},defect=None if ok else 'wrong number')
print(json.dumps(dict({k:grade(v) for k,v in item['answers'].items()}, tokens=6)))
""")
    for order in (0, 1):
        monkeypatch.setattr(blind.secrets, "randbelow", lambda n: order)
        assert (
            cli.main(
                [
                    "--project",
                    str(tmp_path),
                    "eval",
                    "blind",
                    "--model",
                    "fixture",
                    "--dataset",
                    str(dataset),
                    "--baseline-runner",
                    str(tmp_path / "base.py"),
                    "--harness-runner",
                    str(tmp_path / "harness.py"),
                    "--judge",
                    str(judge),
                    "--token-budget",
                    "10",
                ]
            )
            == 0
        )
        rows = json.loads(capsys.readouterr().out)["runs"]
        assert [r["passed"] for r in rows] == [False, True]
        assert all(r["budget_warning"] for r in rows)
    report = evals.compare(Project(tmp_path))["independent"]
    assert report["pairs"] == 2 and report["percentage_points"] == 100
    assert report["relative_percent"] is None
    assert report["harness"]["tokens"]["per_success"] == 15


def test_coverage():
    rows = [
        dict(
            case="A",
            cohort="fixed",
            pair_id=str(i),
            variant=v,
            assessment="blind",
            tokens=1000,
            passed=i < 2,
            cost=None,
        )
        for i in range(4)
        for v in ("baseline", "harness")
    ]
    assert blind.efficiency(rows)["baseline"]["tokens"]["per_success"] == 2000
    mixed = blind.efficiency(
        rows + [dict(r, cohort="other", model="model2", tokens=500) for r in rows]
    )
    assert len(mixed["groups"]) == 2 and "baseline" not in mixed
    assert {g["baseline"]["tokens"]["per_success"] for g in mixed["groups"]} == {
        1000,
        2000,
    }
    rows[0]["tokens"] = None
    assert blind.efficiency(rows)["baseline"]["tokens"] == dict(
        coverage=3, per_success=None, reason="incomplete"
    )
    rows[1]["assessment"] = "simulation"
    assert blind.efficiency(rows)["excluded"] == 2


def test_partial_stage_minimum():
    stages = {"execution": {"tokens": 200}, "review": {}}
    with pytest.raises(blind.HarnessError, match="inconsistent"):
        blind._usage({"tokens": 1, "stages": stages})
    assert blind._usage({"tokens": 250, "stages": stages})["tokens"] == 250
    assert blind._usage({"stages": stages})["tokens"] is None


def test_reject_oversized_and_deep_json(tmp_path):
    with pytest.raises(blind.HarnessError, match="deeply nested"):
        blind._parse(b"[" * 2000 + b"]" * 2000)
    with pytest.raises(blind.HarnessError, match="1 MiB"):
        blind._invoke(b"print('x'*1100000)", {}, 10)
    path = tmp_path / "large"
    path.write_bytes(b"x" * (blind.MAX_BYTES + 1))
    with pytest.raises(blind.HarnessError, match="1 MiB"):
        blind._read(path)
