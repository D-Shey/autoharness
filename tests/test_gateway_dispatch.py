"""Dispatch contracts for built-in and dynamically registered gateway tools."""

import pytest

from autoharness import gateway


def test_builtin_registry_covers_advertised_tools():
    assert set(gateway.Gateway._HANDLERS) == {tool["name"] for tool in gateway.META_TOOLS}
    assert len(set(gateway.Gateway._HANDLERS.values())) == len(gateway.META_TOOLS)


@pytest.mark.parametrize("name", [tool["name"] for tool in gateway.META_TOOLS])
def test_builtin_dispatch_validates_before_handler(tmp_path, monkeypatch, name):
    gw = gateway.Gateway(tmp_path, lambda _: None, lambda _: None)
    original = {"input": "original"}
    validated = {"input": "validated"}
    events = []

    def validate(tool_name, arguments):
        assert tool_name == name
        assert arguments is original
        events.append("validate")
        return validated

    def handler(arguments):
        assert arguments is validated
        events.append("handle")
        return gateway._text(name)

    monkeypatch.setattr(gw, "_validate_file_arguments", validate)
    monkeypatch.setattr(gw, gw._HANDLERS[name], handler)
    assert gw._call({"name": name, "arguments": original}) == gateway._text(name)
    assert events == ["validate", "handle"]


def test_rejected_arguments_never_reach_handler(tmp_path, monkeypatch):
    gw = gateway.Gateway(tmp_path, lambda _: None, lambda _: None)

    def fail_if_called(arguments):
        pytest.fail("Boundary rejection must stop dispatch")

    monkeypatch.setattr(gw, gw._HANDLERS["harness_codemap"], fail_if_called)
    result = gw._call({"name": "harness_codemap", "arguments": {"path": "../outside.py"}})
    assert result["isError"]
    assert "outside project" in result["content"][0]["text"].lower()


def test_native_dispatch_and_unknown_tool_compatibility(tmp_path):
    gw = gateway.Gateway(tmp_path, lambda _: None, lambda _: None)
    gw.tools["example"] = [{"name": "echo"}]
    forwarded = []

    class Client:
        def alive(self):
            return True

        def call_tool(self, name, arguments):
            forwarded.append((name, arguments))
            return gateway._text(arguments["message"])

    gw.clients["example"] = Client()
    result = gw._call({"name": gateway.native_name("example", "echo"), "arguments": {"message": "hello"}})
    assert result == gateway._text("hello")
    assert forwarded == [("echo", {"message": "hello"})]
    unknown = gw._call({"name": "missing"})
    assert unknown == gateway._text("unknown tool 'missing'; call harness_tools to see what is available", True)
