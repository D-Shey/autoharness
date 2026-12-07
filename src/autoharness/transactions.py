"""Serialized, recoverable file commits. Journals live outside the repository.

A committed intent is rolled forward on the next CLI operation. Recovery refuses
to overwrite a file edited after interruption. OS locks are released on process
exit; an old lock file is harmless and must never be deleted while in use.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

_guard = threading.Lock()
_locks: dict[str, threading.RLock] = {}
_local = threading.local()


def _directory(root: Path) -> Path:
    from autoharness.state_primitives import home
    key = hashlib.sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()
    return home() / 'transactions' / key


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


@contextmanager
def locked(root: Path):
    directory = _directory(root)
    key = str(directory)
    with _guard:
        lock = _locks.setdefault(key, threading.RLock())
    with lock:
        held: set[str] = getattr(_local, 'held', set())
        if key in held:
            yield
            return
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / 'writer.lock').open('a+b') as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b'0')
                stream.flush()
            deadline = time.monotonic() + 30
            while True:
                try:
                    stream.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        getattr(msvcrt, 'locking')(stream.fileno(), getattr(msvcrt, 'LK_NBLCK'), 1)
                    else:
                        import fcntl
                        getattr(fcntl, 'flock')(stream.fileno(), getattr(fcntl, 'LOCK_EX') | getattr(fcntl, 'LOCK_NB'))
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise OSError('another autoharness operation holds the project lock')
                    time.sleep(0.05)
            _local.held = held | {key}
            try:
                yield
            finally:
                _local.held = held
                stream.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    getattr(msvcrt, 'locking')(stream.fileno(), getattr(msvcrt, 'LK_UNLCK'), 1)
                else:
                    import fcntl
                    getattr(fcntl, 'flock')(stream.fileno(), getattr(fcntl, 'LOCK_UN'))


def _target(root: Path, rel: str) -> Path:
    root = root.resolve()
    path = root / rel
    if not path.resolve().is_relative_to(root):
        raise OSError('transaction path escapes the project')
    for part in [path, *path.parents]:
        if part == root:
            break
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise OSError('transaction cannot write through a filesystem link')
    return path


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def recover(root: Path) -> None:
    with locked(root):
        journal = _directory(root) / 'pending.json'
        if not journal.exists():
            return
        entries = json.loads(journal.read_text('utf-8'))['files']
        writes = []
        # Validate every file before completing any remaining write.
        for entry in entries:
            path = _target(root, entry['path'])
            data = base64.b64decode(entry['after'], validate=True)
            current = path.read_bytes() if path.exists() else None
            if current == data:
                continue
            if _digest(current) != entry['before']:
                raise OSError(f'{path} changed after an interrupted operation; recovery journal: {journal}')
            writes.append((path, data))
        for path, data in writes:
            atomic_write(path, data)
        journal.unlink()


def commit(root: Path, updates: dict[Path, str]) -> None:
    with locked(root):
        recover(root)
        entries = []
        for path, text in updates.items():
            rel = str(path.relative_to(root))
            path = _target(root, rel)
            before = path.read_bytes() if path.exists() else None
            data = text.encode('utf-8')
            entries.append({'path': rel, 'before': _digest(before),
                            'after': base64.b64encode(data).decode('ascii')})
        journal = _directory(root) / 'pending.json'
        atomic_write(journal, json.dumps({'files': entries}).encode('utf-8'))
        recover(root)


# --- Workspace File Rewind Snapshots (DeepSeek-Reasonix-rs pattern) ---

_MAX_REWIND_SNAPSHOTS = 20


def _snapshots_file(root: Path) -> Path:
    return _directory(root) / 'rewind_snapshots.json'


def _load_snapshots(root: Path) -> list[dict]:
    path = _snapshots_file(root)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text('utf-8'))
        return list(data) if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def snapshot_files(root: Path, paths: list[Path], label: str = '') -> dict:
    """Capture an in-place snapshot of workspace files for non-Git file rewind."""
    root_resolved = root.resolve()
    with locked(root_resolved):
        files_state: dict[str, dict] = {}
        for raw in paths:
            p = raw if raw.is_absolute() else (root_resolved / raw)
            rel = p.relative_to(root_resolved).as_posix()
            target = _target(root_resolved, rel)
            if target.is_dir():
                raise OSError(f'cannot snapshot directory: {rel}')
            if target.is_file():
                raw_bytes = target.read_bytes()
                files_state[rel] = {
                    'exists': True,
                    'sha256': _digest(raw_bytes),
                    'content_b64': base64.b64encode(raw_bytes).decode('ascii'),
                }
            else:
                files_state[rel] = {'exists': False, 'sha256': None, 'content_b64': None}

        snapshots = _load_snapshots(root_resolved)
        snap_id = f'snap_{time.time_ns()}_{uuid.uuid4().hex[:6]}'
        entry = {
            'id': snap_id,
            'label': label,
            'created_at': time.time(),
            'files': files_state,
        }
        snapshots.append(entry)
        if len(snapshots) > _MAX_REWIND_SNAPSHOTS:
            snapshots = snapshots[-_MAX_REWIND_SNAPSHOTS:]
        atomic_write(_snapshots_file(root_resolved), json.dumps(snapshots).encode('utf-8'))
        return {'id': snap_id, 'label': label, 'file_count': len(files_state), 'files': sorted(files_state)}


def list_snapshots(root: Path) -> list[dict]:
    """Return metadata of stored file-rewind snapshots (newest last)."""
    snapshots = _load_snapshots(root.resolve())
    return [
        {
            'id': s['id'],
            'label': s.get('label', ''),
            'created_at': s.get('created_at'),
            'files': sorted(s.get('files', {})),
        }
        for s in snapshots
    ]


def rewind_snapshot(root: Path, snapshot_id: str = '') -> dict:
    """Restore workspace files to the latest (or specified) snapshot without Git."""
    root_resolved = root.resolve()
    with locked(root_resolved):
        snapshots = _load_snapshots(root_resolved)
        if not snapshots:
            raise OSError('no file-rewind snapshots recorded for this workspace')
        target_snap = None
        if snapshot_id:
            for s in snapshots:
                if s['id'] == snapshot_id:
                    target_snap = s
                    break
            if target_snap is None:
                raise OSError(f'snapshot not found: {snapshot_id}')
        else:
            target_snap = snapshots[-1]

        restored: list[str] = []
        deleted: list[str] = []
        prepared = []
        for rel, state in target_snap.get('files', {}).items():
            path = _target(root_resolved, rel)
            if path.is_dir():
                raise OSError(f'cannot overwrite directory during rewind: {rel}')
            data = base64.b64decode(state['content_b64'], validate=True) if state.get('exists') else None
            if data is not None and _digest(data) != state.get('sha256'):
                raise OSError(f'corrupt snapshot content: {rel}')
            prepared.append((rel, state, path, data))

        for rel, state, path, data in prepared:
            if state.get('exists'):
                if path.is_dir():
                    raise OSError(f'cannot overwrite directory during rewind: {rel}')
                data = base64.b64decode(state['content_b64'], validate=True)
                if not path.exists() or path.read_bytes() != data:
                    atomic_write(path, data)
                    restored.append(rel)
            else:
                if path.is_dir():
                    raise OSError(f'cannot remove directory during rewind: {rel}')
                if path.exists():
                    path.unlink()
                    deleted.append(rel)

        return {
            'status': 'ok',
            'snapshot_id': target_snap['id'],
            'label': target_snap.get('label', ''),
            'restored': sorted(restored),
            'deleted': sorted(deleted),
        }
