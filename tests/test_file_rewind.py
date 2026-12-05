import argparse
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

from autoharness import transactions
from autoharness.commands.subsystems import cmd_rewind


def test_file_rewind_restores_modified_and_deletes_created_files(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "ah_home"))
    target = tmp_path / "scene.svg"
    new_file = tmp_path / "temp_layer.svg"
    target.write_text("<svg>v1</svg>", encoding="utf-8")

    snap = transactions.snapshot_files(tmp_path, [target, new_file], label="before-edit")
    assert snap["file_count"] == 2

    target.write_text("<svg>broken</svg>", encoding="utf-8")
    new_file.write_text("<svg>extra</svg>", encoding="utf-8")

    snaps = transactions.list_snapshots(tmp_path)
    assert len(snaps) == 1
    assert snaps[0]["label"] == "before-edit"

    res = transactions.rewind_snapshot(tmp_path, snapshot_id=snap["id"])
    assert res["status"] == "ok"
    assert target.read_text(encoding="utf-8") == "<svg>v1</svg>"
    assert not new_file.exists()
    assert "scene.svg" in res["restored"]
    assert "temp_layer.svg" in res["deleted"]


def test_file_rewind_rejects_path_escape_and_directories(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "ah_home"))
    outside = tmp_path.parent / "outside.txt"
    with pytest.raises((OSError, ValueError)):
        transactions.snapshot_files(tmp_path, [outside])

    subdir = tmp_path / "subdir"
    subdir.mkdir()
    with pytest.raises(OSError, match="directory"):
        transactions.snapshot_files(tmp_path, [subdir])

    # Creating a directory where an absent file was snapshotted must raise OSError on rewind
    absent_then_dir = tmp_path / "became_dir"
    snap_absent = transactions.snapshot_files(tmp_path, [absent_then_dir])
    assert snap_absent["files"] == ["became_dir"]
    absent_then_dir.mkdir()
    with pytest.raises(OSError, match="directory"):
        transactions.rewind_snapshot(tmp_path, snapshot_id=snap_absent["id"])

    # Replacing an existing snapshotted file with a directory must also raise OSError on rewind
    file_then_dir = tmp_path / "replaced_by_dir"
    file_then_dir.write_text("v1", encoding="utf-8")
    snap_exist = transactions.snapshot_files(tmp_path, [file_then_dir])
    file_then_dir.unlink()
    file_then_dir.mkdir()
    with pytest.raises(OSError, match="directory"):
        transactions.rewind_snapshot(tmp_path, snapshot_id=snap_exist["id"])


def test_cli_cmd_rewind_handles_errors_cleanly(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("AUTOHARNESS_HOME", str(tmp_path / "ah_home"))
    proj = SimpleNamespace(root=tmp_path)

    # Error: apply with no snapshots returns exit code 1 and JSON error
    rc = cmd_rewind(argparse.Namespace(action="apply", id="missing"), proj, None)
    assert rc == 1
    err_out = json.loads(capsys.readouterr().out)
    assert err_out["status"] == "error"

    # Success: snapshot -> modify -> apply via cmd_rewind
    f = tmp_path / "app.py"
    f.write_text("x = 1\n", encoding="utf-8")
    rc = cmd_rewind(argparse.Namespace(action="snapshot", paths=[str(f)], label="v1"), proj, None)
    assert rc == 0
    snap_out = json.loads(capsys.readouterr().out)
    assert snap_out["status"] == "ok"

    f.write_text("x = 999\n", encoding="utf-8")
    rc = cmd_rewind(argparse.Namespace(action="apply", id=snap_out["snapshot"]["id"]), proj, None)
    assert rc == 0
    apply_out = json.loads(capsys.readouterr().out)
    assert apply_out["status"] == "ok"
    assert f.read_text(encoding="utf-8") == "x = 1\n"
