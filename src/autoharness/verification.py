"""Reusable, evidence-oriented checks for common project tasks."""
from __future__ import annotations

from autoharness.env import HarnessError


GUIDES = {
    "browser": {
        "brief_verify": "Open the affected page in a browser, exercise the user path with stable locators, assert 0 console/page errors and 0 HTTP >=500 responses, save a screenshot and result log.",
        "steps": [
            "Start the app using its documented development command, open the affected route, and attach console (`error`), `pageerror`, and network (`status >= 500`) listeners.",
            "Use resilient locators (`get_by_role`, `get_by_test_id`; avoid brittle XPath/CSS index selectors or fixed sleeps) to exercise the user path.",
            "Assert the visible DOM/state transition and relevant navigation after the interaction.",
            "Assert 0 uncaught console/page errors and 0 HTTP >= 500 responses; capture a screenshot at the final state.",
        ],
        "evidence": "Screenshot plus browser or Playwright output with the route, assertion result, and zero console/5xx error confirmation.",
    },
    "api": {
        "brief_verify": "Send a real request to the affected API route, assert status and response fields, test one failure case, save request/response evidence.",
        "steps": [
            "Start the service and send a request to the affected route with curl or an API test client.",
            "Assert status code, response schema and one relevant value; repeat with an invalid request.",
            "Save redacted request/response samples and the assertion output.",
        ],
        "evidence": "API test output or redacted request/response file with assertions.",
    },
    "api-client": {
        "brief_verify": "Save a real response of the third-party API as the reference, check the code's output against a separate request, and check its behaviour on an unreachable host, an error status and an unexpected answer.",
        "steps": [
            "Send the real request with curl first and save the raw response as a reference: that is what the code must parse.",
            "Run the code and compare every value it prints or returns with a separate request made at the same time.",
            "Point it at an unreachable host, an error status and a malformed or unexpected answer (missing, zero or non-numeric values); "
            "check each gives a clear error and the documented exit code or exception, not a traceback or a wrong value.",
            "Check the code stays within the user's constraints (dependencies, runtime, keys kept out of the source).",
        ],
        "evidence": "The saved raw response plus the output of the comparison and failure checks.",
    },
    "logs": {
        "brief_verify": "Exercise the affected path, inspect service logs for the expected event and new errors, save a bounded log excerpt.",
        "steps": [
            "Start the service with logs captured to a file and note the start time.",
            "Exercise the affected request or job, then search the new log interval for its correlation ID.",
            "Check expected event and absence of new errors; redact secrets before saving an excerpt.",
        ],
        "evidence": "Timestamped, redacted log excerpt plus the action that produced it.",
    },
    "database": {
        "brief_verify": "Run the affected database operation on disposable data, assert rows and rollback or cleanup, save query/test output.",
        "steps": [
            "Use a disposable test database or transaction and seed the minimum fixture.",
            "Run the operation and assert resulting rows, constraints and one failure case.",
            "Rollback or clean up; save test output without credentials or personal data.",
        ],
        "evidence": "Database test output showing assertions and cleanup or rollback.",
    },
}


def guide(kind: str) -> dict:
    if kind not in GUIDES:
        raise HarnessError(f"unknown verification kind {kind!r}")
    return GUIDES[kind]


def verify_visual_artifact(
    artifact_path: str | object,
    required_markers: list[str] | None = None,
    min_bytes: int = 128,
) -> dict:
    """Code-driven structural verification for generated visual/SVG/raster artifacts."""
    from pathlib import Path

    path = Path(str(artifact_path))
    if not path.is_file():
        return {"passed": False, "reason": "missing_file", "path": str(path)}
    data = path.read_bytes()
    if len(data) < min_bytes:
        return {"passed": False, "reason": "too_small", "bytes": len(data), "min_bytes": min_bytes}

    suffix = path.suffix.lower()
    if suffix == ".svg":
        text = data.decode("utf-8", errors="replace")
        if "<svg" not in text.lower() or "</svg>" not in text.lower():
            return {"passed": False, "reason": "invalid_svg_structure"}
        missing = [m for m in (required_markers or []) if m not in text]
        if missing:
            return {"passed": False, "reason": "missing_markers", "missing": missing}
    elif suffix == ".png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return {"passed": False, "reason": "invalid_png_header"}

    return {"passed": True, "reason": "ok", "bytes": len(data), "path": str(path)}
