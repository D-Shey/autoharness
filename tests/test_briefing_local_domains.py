from __future__ import annotations

import pytest

from autoharness.commands import briefing
from autoharness.env import HarnessError


def test_check_domains_allows_kept_skill_and_have_mcp_without_redundant_search():
    searches = [{"query": "reference", "results": []}]
    text = (
        "cyber-noir svg composition: skill local:svg-noir (searched: svg-noir); "
        "visual rendering: mcp playwright (searched: visual)"
    )
    candidates = "local:svg-noir: take, local skill; playwright: take, configured MCP"

    # Without kept/have_mcp, missing search still raises HarnessError
    with pytest.raises(HarnessError, match="no search `svg-noir`"):
        briefing._check_domains(text, [], candidates, searches)

    # With kept skill and configured MCP, no redundant search is required
    res = briefing._check_domains(
        text,
        [],
        candidates,
        searches,
        kept=("svg-noir",),
        have_mcp=("playwright",),
    )
    assert res == text
