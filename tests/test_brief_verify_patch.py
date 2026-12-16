import json

import pytest

from autoharness import cli
from autoharness.commands import briefing
from autoharness.env import Project


@pytest.mark.parametrize("old_field,old_value,new_flag,new_value", [
    ("verify", "python check.py", "--verify-template", "browser"),
    ("verify_template", "browser", "--verify", "python replacement.py"),
])
def test_patch_replaces_verification_kind_and_preserves_other_fields(tmp_path, old_field, old_value, new_flag, new_value):
    task = Project(tmp_path).init_task("fixture")
    parser = cli.build_parser()
    initial = parser.parse_args(["brief", "--goal", "original goal", "--inputs", "original input",
                                "--expects", "original expectations", "--constraints", "none",
                                "--method", "original method", "--domains", "original domains",
                                "--gaps", "none: existing tools", "--candidates", "original candidates",
                                "--preserve", "existing behavior", "--" + old_field.replace("_", "-"), old_value])
    briefing._merge_brief_draft(initial, task)
    patched = parser.parse_args(["brief", "--patch", new_flag, new_value])
    briefing._merge_brief_draft(patched, task)
    new_field = new_flag[2:].replace("-", "_")
    assert getattr(patched, old_field) is None
    assert getattr(patched, new_field) == new_value
    assert patched.goal == "original goal" and patched.preserve == "existing behavior"
    saved = json.loads((task.dir / "brief.draft.json").read_text(encoding="utf-8"))
    assert old_field not in saved
    assert saved[new_field] == new_value and saved["inputs"] == "original input"


def test_patch_keeps_existing_verification_when_changing_goal(tmp_path):
    task = Project(tmp_path).init_task("fixture")
    draft = dict.fromkeys(briefing._BRIEF_REQUIRED_FIELDS, "unchanged")
    draft["verify"] = "python check.py"
    (task.dir / "brief.draft.json").write_text(json.dumps(draft), encoding="utf-8")
    args = cli.build_parser().parse_args(["brief", "--patch", "--goal", "updated goal"])
    briefing._merge_brief_draft(args, task)
    assert args.verify == "python check.py" and args.verify_template is None
    assert args.goal == "updated goal" and args.inputs == "unchanged"
