"""Tests for vctx lossless demand paging and KV-cache break-even math."""
from __future__ import annotations

import json
import pytest

from autoharness import compression, context_pruning, gateway


def test_save_and_read_ref_deterministic_and_bounded(tmp_path):
    raw = "\n".join(f"line-{i}: payload" for i in range(1, 51))
    first = compression.save_ref(raw, project_root=tmp_path)
    second = compression.save_ref(raw, project_root=tmp_path)

    assert first["ref_id"] == second["ref_id"]
    assert first["ref_id"].startswith("ref_")
    assert len(first["ref_id"]) == 16  # "ref_" + 12 hex
    assert first["total_lines"] == 50
    assert "harness_read_ref" in first["placeholder"]

    refs_dir = tmp_path / ".autoharness" / "refs"
    assert list(refs_dir.glob("*.log")) == [refs_dir / f"{first['ref_id']}.log"]

    slice_res = compression.read_ref(first["ref_id"], project_root=tmp_path, start_line=10, end_line=15)
    assert slice_res["status"] == "ok"
    assert slice_res["start_line"] == 10
    assert slice_res["end_line"] == 15
    assert slice_res["has_more"] is True
    assert slice_res["content"].splitlines() == [f"line-{i}: payload" for i in range(10, 16)]

    tail_res = compression.read_ref(first["ref_id"], project_root=tmp_path, start_line=48, end_line=100)
    assert tail_res["end_line"] == 50
    assert tail_res["has_more"] is False


@pytest.mark.parametrize("bad_id", ["../secret", "ref_../../etc/passwd", "foo/bar", "ref_ZZZZZZZZZZZZ", "ref_01234567", ""])
def test_read_ref_rejects_invalid_and_traversal_ids(tmp_path, bad_id):
    with pytest.raises(ValueError, match="Invalid ref_id"):
        compression.read_ref(bad_id, project_root=tmp_path)


def test_read_ref_missing_returns_error(tmp_path):
    res = compression.read_ref("ref_0123456789ab", project_root=tmp_path)
    assert res["status"] == "error"
    assert "not found" in res["error"].lower()


def test_compress_output_attaches_lossless_ref(tmp_path):
    raw = "\n".join(f"[DEBUG] tick {i}" for i in range(80)) + "\nTraceback (most recent call last):\n  File 'a.py', line 1\nValueError: boom"
    res = compression.compress_output(raw, kind="traceback", save_raw=True, save_dir=str(tmp_path))
    assert "ref_id" in res
    assert "ref_placeholder" in res
    restored = compression.read_ref(res["ref_id"], project_root=tmp_path, start_line=1, end_line=200)
    assert restored["status"] == "ok"
    assert restored["content"] == raw

    report = compression.format_compressed_report(res)
    assert res["ref_id"] in report
    assert "harness_read_ref" in report


def test_compact_session_uses_compressed_text_and_saves_ref(tmp_path):
    long_log = "\n".join(f"item {i}: ok" for i in range(100)) + "\nTraceback (most recent call last):\n  File 'x.py', line 9\nRuntimeError: needle_error"
    steps = [
        {"step": 0, "type": "USER_INPUT", "content": "goal"},
        {"step": 1, "type": "TOOL_OUTPUT", "content": long_log},
        {"step": 2, "type": "PLANNER_RESPONSE", "content": "recent step"},
    ]
    res = context_pruning.compact_session_transcript(
        steps,
        project_root=tmp_path,
        session_id="vctx-test",
        keep_last=1,
        epoch_size=10,
        anchor_steps=1,
        save_disk=True,
    )
    assert res["status"] == "ok"
    assert "kv_breakeven" in res
    distilled = res["steps"][1]
    assert distilled["tier"] == "distill"
    assert "RuntimeError: needle_error" in distilled["content"]
    assert "ref_id" in distilled
    assert distilled["ref_id"] in distilled["content"]


def test_kv_breakeven_cloud_and_local():
    # Cloud: huge suffix, tiny cold evictable block, few remaining turns -> defer
    defer = context_pruning.evaluate_compaction_breakeven(
        cold_evictable_tokens=200,
        suffix_tokens=10_000,
        remaining_turns=2,
        cache_read_cost=0.1,
        cache_write_cost=1.25,
        mode="cloud",
        context_used_tokens=20_000,
        context_limit_tokens=200_000,
    )
    assert defer["should_compact"] is False
    assert defer["net_benefit"] < 0

    # Cloud: large cold block, many remaining turns -> compact
    go = context_pruning.evaluate_compaction_breakeven(
        cold_evictable_tokens=30_000,
        suffix_tokens=1_000,
        remaining_turns=10,
        cache_read_cost=0.1,
        cache_write_cost=1.25,
        mode="cloud",
        context_used_tokens=40_000,
        context_limit_tokens=200_000,
    )
    assert go["should_compact"] is True
    assert go["net_benefit"] > 0

    # Cloud: hard guard at >= 85% context utilization overrides negative break-even
    hard = context_pruning.evaluate_compaction_breakeven(
        cold_evictable_tokens=100,
        suffix_tokens=50_000,
        remaining_turns=1,
        mode="cloud",
        context_used_tokens=175_000,
        context_limit_tokens=200_000,
    )
    assert hard["should_compact"] is True
    assert "hard context guard" in hard["reason"]

    # Local: 65% high-water mark
    local_low = context_pruning.evaluate_compaction_breakeven(
        cold_evictable_tokens=5000, suffix_tokens=1000, mode="local",
        context_used_tokens=6000, context_limit_tokens=10_000,
    )
    assert local_low["should_compact"] is False
    local_high = context_pruning.evaluate_compaction_breakeven(
        cold_evictable_tokens=5000, suffix_tokens=1000, mode="local",
        context_used_tokens=7000, context_limit_tokens=10_000,
    )
    assert local_high["should_compact"] is True


def test_compact_session_respect_kv_breakeven_defers(tmp_path):
    steps = [
        {"step": 0, "type": "USER_INPUT", "content": "anchor"},
        {"step": 1, "type": "TOOL_OUTPUT", "content": "x" * 400},
        {"step": 2, "type": "PLANNER_RESPONSE", "content": "y" * 20_000},
    ]
    res = context_pruning.compact_session_transcript(
        steps,
        project_root=tmp_path,
        keep_last=1,
        anchor_steps=1,
        save_disk=False,
        respect_kv_breakeven=True,
        remaining_turns=1,
    )
    assert res["status"] == "deferred"
    assert res["tokens_saved"] == 0
    assert res["steps"] == steps


def test_gateway_harness_read_ref(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    ref = compression.save_ref("alpha\nbeta\ngamma\ndelta", project_root=root)
    gw = gateway.Gateway(root, lambda _: None, lambda _: None)

    ok = gw._call({
        "name": "harness_read_ref",
        "arguments": {"ref_id": ref["ref_id"], "start_line": 2, "end_line": 3},
    })
    assert not ok.get("isError"), ok
    payload = json.loads(ok["content"][0]["text"])
    assert payload["content"] == "beta\ngamma"

    bad = gw._call({
        "name": "harness_read_ref",
        "arguments": {"ref_id": "../escape"},
    })
    assert bad.get("isError")
    assert "invalid ref_id" in bad["content"][0]["text"].lower()

    bad_line = gw._call({
        "name": "harness_read_ref",
        "arguments": {"ref_id": ref["ref_id"], "start_line": "abc"},
    })
    assert bad_line.get("isError")
    assert "invalid line range argument" in bad_line["content"][0]["text"].lower()
