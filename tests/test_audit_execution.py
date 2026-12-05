from pathlib import Path
import subprocess
import sys

import pytest

from autoharness import drive, followups, sentinel, swarm
from autoharness.env import Project


@pytest.mark.parametrize('prompt', ['', 'Implement the fix'])
def test_swarm_requires_real_executor(tmp_path, prompt):
    result = swarm.default_task_executor(swarm.SwarmTask(id='task', name='task', prompt=prompt), tmp_path)
    assert result['success'] is False
    assert result['returncode'] != 0


def test_drive_cannot_close_noop(tmp_path):
    followups.add(Project(tmp_path), 'fix bug', task_id='audit')
    result = drive.run_drive_loop(tmp_path, task_executor=lambda item: (True, 'done'),
                                  test_command=f'"{sys.executable}" -c "assert 1 == 1"')
    assert result['completed'] == []
    assert len(drive.get_drive_queue(tmp_path)) == 1


def test_drive_requires_postflight_check(tmp_path):
    followups.add(Project(tmp_path), 'fix bug', task_id='audit')
    def execute(item):
        (tmp_path / 'fix.txt').write_text('fixed')
        return True, 'done'
    result = drive.run_drive_loop(tmp_path, task_executor=execute)
    assert result['completed'] == []
    assert len(drive.get_drive_queue(tmp_path)) == 1


def test_snapshot_ids_are_unique(tmp_path):
    one = sentinel.capture_snapshot(tmp_path)
    two = sentinel.capture_snapshot(tmp_path)
    assert one['id'] != two['id']


def test_rollback_preserves_dirty_baseline_and_large_files(tmp_path):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    source = tmp_path / 'module.py'
    source.write_text('committed')
    subprocess.run(['git', 'add', '.'], cwd=tmp_path, check=True)
    subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com',
                    'commit', '-qm', 'baseline'], cwd=tmp_path, check=True)
    source.write_text('user changes')
    notes = tmp_path / 'notes.txt'
    notes.write_bytes(b'x' * 2_100_000)
    snap = sentinel.capture_snapshot(tmp_path)
    source.write_text('broken')
    notes.unlink()
    generated = tmp_path / 'generated.txt'
    generated.write_text('generated')
    result = sentinel.rollback_to_snapshot(tmp_path, snap['id'])
    assert result['status'] == 'ok'
    assert source.read_text() == 'user changes'
    assert notes.read_bytes() == b'x' * 2_100_000
    assert not generated.exists()


def test_drive_failure_restores_preexisting_untracked_file(tmp_path):
    notes = tmp_path / 'notes.txt'
    notes.write_text('user notes')
    followups.add(Project(tmp_path), 'fix bug', task_id='audit')
    def execute(item):
        notes.write_text('broken')
        (tmp_path / 'generated.txt').write_text('generated')
        return False, 'failed'
    result = drive.run_drive_loop(tmp_path, task_executor=execute)
    assert result['failed']
    assert notes.read_text() == 'user notes'
    assert not (tmp_path / 'generated.txt').exists()
