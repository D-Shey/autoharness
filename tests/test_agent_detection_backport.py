import pytest

from autoharness import agents


@pytest.mark.parametrize("env,expected", [
    ({"ANTIGRAVITY_CONVERSATION_ID": "agy-session"}, "agy"),
    ({"ANTIGRAVITY_CONVERSATION_ID": "agy-session", "GEMINI_CLI": "1"}, "agy"),
    ({"ANTIGRAVITY_CONVERSATION_ID": "agy-session", "AUTOHARNESS_AGENT": "codex"}, "codex"),
    ({"ANTIGRAVITY_CONVERSATION_ID": "agy-session", "ZCODE": "1"}, "zcode"),
    ({"ANTIGRAVITY_CONVERSATION_ID": "", "GEMINI_CLI": "1"}, "gemini"),
    ({"CODEX_THREAD_ID": "codex-session"}, "codex"),
])
def test_agent_detection_priority(env, expected):
    assert agents.detect(env) == expected
    assert agents.get(agents.detect(env)).name == expected


def test_agy_conversation_id_is_used_as_its_session():
    env = {"ANTIGRAVITY_CONVERSATION_ID": "agy-session", "GEMINI_CLI": "1"}
    assert agents.session_id(env) == "agy-session"
