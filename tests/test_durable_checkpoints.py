import json
from pathlib import Path
import pytest

from autoharness.drive import CheckpointStore
from autoharness.stencil import check_stencil, compute_grid_convergence


def test_sqlite_checkpoint_store_records_transitions_and_closes_handles(tmp_path: Path):
    store = CheckpointStore(tmp_path)
    store.record_checkpoint("sess-1", "iter-1", "running", metric_score=0.72, metadata={"pass": 1})
    store.record_checkpoint("sess-1", "iter-1", "done", metric_score=0.84, metadata={"pass": 2})

    latest = store.get_latest_checkpoint("sess-1")
    assert latest is not None
    assert latest["step_id"] == "iter-1"
    assert latest["metric_score"] == 0.84

    # Invalid status or invalid state transition must raise ValueError
    with pytest.raises(ValueError):
        store.record_checkpoint("sess-1", "iter-1", "unknown_status")
    with pytest.raises(ValueError):
        store.record_checkpoint("sess-1", "iter-1", "hibernated")

    ok = store.check_convergence_regression("sess-1", 0.83, tolerance=0.02)
    assert ok["regressed"] is False
    bad = store.check_convergence_regression("sess-1", 0.70, tolerance=0.02)
    assert bad["regressed"] is True
    assert bad["delta"] < 0

    # Verify no leaked SQLite file handles prevent deleting the DB on Windows
    store.db_path.unlink()
    assert not store.db_path.exists()


def test_grid_16x9_convergence_and_check_stencil_raster_guard(tmp_path: Path, monkeypatch):
    ref = [[[120, 40, 200] for _ in range(16)] for _ in range(9)]
    same = [[[120, 40, 200] for _ in range(16)] for _ in range(9)]
    distant = [[[0, 255, 0] for _ in range(16)] for _ in range(9)]

    assert compute_grid_convergence(ref, same) == 1.0
    assert 0.0 <= compute_grid_convergence(ref, distant) < 0.5

    stencil_file = tmp_path / "ref.json"
    stencil_file.write_text(json.dumps({"blueprint": {"grid_16x9": ref}}), encoding="utf-8")
    target_img = tmp_path / "out.png"
    target_img.write_bytes(b"fake-png")

    monkeypatch.setattr("autoharness.stencil.extract_image_wireframe", lambda _p: {"error": "PIL missing"})
    res = check_stencil(stencil_file, target_img, project_root=tmp_path)
    assert res["status"] == "error"
    assert res["conforms"] is False
