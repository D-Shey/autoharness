import json
import threading
from pathlib import Path

from autoharness.gateway import Gateway, build_elicitation_request, discover_lazy_skills, load_lazy_skill


def test_lazy_skills_over_mcp_lists_compact_and_loads_on_demand(tmp_path: Path):
    skill_dir = tmp_path / ".autoharness" / "skills" / "demo-dir"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Short summary only.\n---\n\n"
        "# Demo\n\n## Steps\n1. Do step one.\n\n## Verify\nRun pytest.\n",
        encoding="utf-8",
    )

    items = discover_lazy_skills(tmp_path)
    assert len(items) == 1
    assert items[0]["name"] == "demo-skill"
    assert items[0]["description"] == "Short summary only."
    assert "Do step one" not in json.dumps(items)

    # Load by frontmatter name even when directory name differs
    sec = load_lazy_skill(tmp_path, "demo-skill", section="Steps")
    assert sec["status"] == "ok"
    assert "Do step one" in sec["content"]
    assert "Run pytest" not in sec["content"]

    bad = load_lazy_skill(tmp_path, "../escape")
    assert bad["status"] == "error"


def test_gateway_mcp_elicitation_round_trip_and_skill_load(tmp_path: Path):
    skill_dir = tmp_path / ".agents" / "skills" / "frugality"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: frugality\ndescription: Minimal diffs.\n---\nBody text.\n",
        encoding="utf-8",
    )

    sent: list[dict] = []
    gw_ref: list[Gateway] = []

    def fake_write(msg: dict) -> None:
        sent.append(msg)
        if msg.get("method") == "elicitation/create":
            # Simulate client responding asynchronously via handle()
            def reply():
                gw_ref[0].handle({
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {"action": "accept", "content": {"env": "prod"}},
                })
            threading.Thread(target=reply, daemon=True).start()

    gw = Gateway(tmp_path, write=fake_write, log=lambda _s: None, start=tmp_path)
    gw_ref.append(gw)

    # Before initialize with elicitation capability, returns unsupported + request payload
    unsup = gw._call({"name": "harness_elicit", "arguments": {"message": "Env?"}})
    assert json.loads(unsup["content"][0]["text"])["status"] == "unsupported"

    # Initialize declaring client elicitation capability
    gw.handle({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {"elicitation": {}}},
    })

    res_elicit = gw._call({
        "name": "harness_elicit",
        "arguments": {
            "message": "Confirm deployment target",
            "requestedSchema": {"type": "object", "properties": {"env": {"type": "string"}}},
            "timeout": 2.0,
        },
    })
    elicit_json = json.loads(res_elicit["content"][0]["text"])
    assert elicit_json["status"] == "ok"
    assert elicit_json["action"] == "accept"
    assert elicit_json["content"] == {"env": "prod"}
    assert any(m.get("method") == "elicitation/create" for m in sent)

    # Also test harness_skill_load via Gateway._call
    loaded = gw._call({"name": "harness_skill_load", "arguments": {"name": "frugality"}})
    loaded_json = json.loads(loaded["content"][0]["text"])
    assert loaded_json["status"] == "ok"
    assert "Body text." in loaded_json["content"]

    direct = build_elicitation_request("Need API key?", {"type": "object"}, request_id=42)
    assert direct["id"] == 42
    assert direct["method"] == "elicitation/create"
