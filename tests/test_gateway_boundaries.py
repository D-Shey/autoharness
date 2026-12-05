import json
import sys

import pytest

from autoharness import gateway, sandbox


@pytest.mark.parametrize("name,arguments", [
    ("harness_codemap", {"path": "../outside.py"}),
    ("harness_slots", {"action": "diff", "target": "../outside.py"}),
    ("harness_compact_session", {"transcript_path": "../outside.py"}),
    ("harness_compact_session", {"steps": [{"text": "secret"}], "session_id": "../../escape"}),
    ("harness_sentinel_rollback", {"snapshot_id": "../../../outside"}),
    ("harness_swarm_status", {"plan_id": "../outside.py"}),
])
def test_gateway_rejects_paths_outside_project(tmp_path, name, arguments):
    root = tmp_path / "project"
    root.mkdir()
    (tmp_path / "outside.py").write_text("def outside_secret(): pass\n", encoding="utf-8")
    gw = gateway.Gateway(root, lambda _: None, lambda _: None)
    result = gw._call({"name": name, "arguments": arguments})
    assert result.get("isError"), result
    assert "outside project" in result["content"][0]["text"].lower()


@pytest.mark.parametrize("absolute", [False, True])
def test_codemap_rejects_absolute_and_symlink_escape(tmp_path, absolute):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("def outside_secret(): pass\n", encoding="utf-8")
    path = outside
    if not absolute:
        path = root / "linked.py"
        try:
            path.symlink_to(outside)
        except OSError:
            pytest.skip("symlinks are unavailable")
    gw = gateway.Gateway(root, lambda _: None, lambda _: None)
    result = gw._call({"name": "harness_codemap", "arguments": {"path": str(path)}})
    assert result.get("isError"), result
    assert "outside project" in result["content"][0]["text"].lower()


@pytest.mark.parametrize("operation", [
    "p.getBuiltinModule('fs').readFileSync(process_path, 'utf8')",
    "p.getBuiltinModule('fs').writeFileSync(process_path, 'changed')",
    "p.getBuiltinModule('child_process').spawnSync(p.execPath, ['-e', '0'])",
    "new (p.getBuiltinModule('worker_threads').Worker)('0', {eval: true})",
])
def test_runner_denies_vm_escape_host_capabilities(tmp_path, operation):
    target = tmp_path / "private.txt"
    target.write_text("private", encoding="utf-8")
    code = (
        "const p = console.log.constructor('return process')();\n"
        f"const process_path = {json.dumps(str(target))};\n"
        f"return {operation};"
    )
    result = sandbox.execute(code, forward_fn=lambda *_: {})
    assert result.get("isError"), result
    assert "restricted" in result["error"] or "denied" in result["error"].lower()
    assert target.read_text(encoding="utf-8") == "private"


def test_runner_cannot_inherit_permission_grants(tmp_path, monkeypatch):
    target = tmp_path / "private.txt"
    target.write_text("private", encoding="utf-8")
    monkeypatch.setenv("NODE_OPTIONS", "--allow-fs-read=*")
    result = sandbox.execute(
        "const p = console.log.constructor('return process')(); "
        f"return p.getBuiltinModule('fs').readFileSync({json.dumps(str(target))}, 'utf8');",
        forward_fn=lambda *_: {},
    )
    assert result.get("isError"), result
    assert "restricted" in result["error"]


def test_runner_unsupported_runtime_fails_closed():
    result = sandbox.execute("return 42;", forward_fn=lambda *_: {}, node_binary=sys.executable)
    assert result.get("isError"), result
    assert "Permission Model" in result["error"]


def test_runner_and_gateway_advertise_javascript_only():
    result = sandbox.execute("const x: number = 42; return x;", forward_fn=lambda *_: {})
    assert result.get("isError"), result
    description = next(t["description"] for t in gateway.META_TOOLS if t["name"] == "harness_execute")
    assert "TypeScript" not in description


@pytest.mark.parametrize("path", [".", ".autoharness"])
def test_gateway_rejects_nested_symlink_escape(tmp_path, path):
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "private.py"
    outside.write_text("def outside_secret(): pass\n", encoding="utf-8")
    base = root / path
    base.mkdir(exist_ok=True)
    try:
        (base / "linked.py").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks are unavailable")
    gw = gateway.Gateway(root, lambda _: None, lambda _: None)
    result = gw._call({"name": "harness_codemap", "arguments": {}})
    assert result.get("isError"), result
    assert "outside project" in result["content"][0]["text"].lower()


def test_gateway_accepts_relative_paths_from_project_not_cwd(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "module.py").write_text("def inside_project(): pass\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    gw = gateway.Gateway(root, lambda _: None, lambda _: None)
    result = gw._call({"name": "harness_codemap", "arguments": {"path": "module.py"}})
    assert not result.get("isError"), result
    assert "inside_project" in result["content"][0]["text"]


def test_gateway_rejects_snapshot_payload_path_escape(tmp_path):
    metadata = tmp_path / ".autoharness"
    metadata.mkdir()
    (metadata / "sentinel.json").write_text(json.dumps({
        "active_snapshot": {"id": "../../../outside", "all_files": {}}
    }), encoding="utf-8")
    gw = gateway.Gateway(tmp_path, lambda _: None, lambda _: None)
    result = gw._call({"name": "harness_sentinel_rollback", "arguments": {}})
    assert result.get("isError"), result
    assert "outside project" in result["content"][0]["text"].lower()
