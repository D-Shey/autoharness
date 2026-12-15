"""Small mutation suite using only synthetic fixtures and disposable source copies."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from autoharness import hooks, probes


def test_hook_matrix():
    report = probes.probe()
    assert report["checked"] == 160
    assert not report["failures"], report


def run_copy(folder, original, changed):
    if changed == original:
        return "equivalent", "identical source"
    package = folder / "autoharness"
    (package / "hooks.py").write_text(changed, encoding="utf-8")
    try:
        run = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "from pathlib import Path; from autoharness import hooks; "
                "assert Path(hooks.__file__).resolve().parent == Path('autoharness').resolve(); "
                "from autoharness.probes import probe; import json; print(json.dumps(probe()))",
            ],
            cwd=folder,
            capture_output=True,
            timeout=60,
            text=True,
        )
    except subprocess.TimeoutExpired:
        return "timeout", "60s"
    if run.returncode:
        return (
            "environment" if "ModuleNotFoundError:" in run.stderr else "crash"
        ), run.stderr[-500:]
    failures = json.loads(run.stdout)["failures"]
    return ("detected", failures[0]) if failures else ("missed", None)


def test_hook_mutations(tmp_path):
    package = Path(hooks.__file__).parent
    shutil.copytree(
        package,
        tmp_path / "autoharness",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    original = (package / "hooks.py").read_text(encoding="utf-8")
    assert run_copy(tmp_path, None, original) == ("missed", None)
    for name, old, new in [
        (
            "last segment",
            "for words in commands if words[:1]",
            "for words in commands[-1:] if words[:1]",
        ),
        (
            "lost argument",
            "words[1:] for words in commands",
            "words[1:2] for words in commands",
        ),
        (
            "forced denial",
            "return 0  # the skill and its CLI",
            "return _deny('fixture')  # the skill and its CLI",
        ),
    ]:
        result, reason = run_copy(tmp_path, original, original.replace(old, new, 1))
        print(name, result, reason)
        assert result == "detected", (name, reason)
        assert reason["expected"] != reason["actual"]
    assert run_copy(tmp_path, original, "raise RuntimeError()")[0] == "crash"
    assert (
        run_copy(tmp_path, original, "import missing_cv2_fixture")[0] == "environment"
    )


def scene_errors(svg):
    figure = ET.fromstring(svg).find("rect")
    errors = set()
    if not 200 <= int(figure.get("x")) <= 275:
        errors.add("geometry")
    red, green, blue = bytes.fromhex(figure.get("fill")[1:])
    if min(red, blue) <= green + 30:
        errors.add("palette")
    return errors


def test_war_controls():
    source = '<svg><rect x="239" fill="#ca36ef"/></svg>'
    assert not scene_errors(source)
    assert scene_errors(source.replace("239", "320")) == {"geometry"}
    assert scene_errors(source.replace("ca36ef", "33ee99")) == {"palette"}
