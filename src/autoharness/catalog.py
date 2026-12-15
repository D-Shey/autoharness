"""Curated capability catalog and keyword-based task classification."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from importlib import resources

from autoharness import lang, text


URL = re.compile(r"https?://|\bwww\.|\b[\w-]+\.(?:org|com|net|io|dev|gov|edu|info|app|ru)\b(?!\.)", re.IGNORECASE)


@dataclass
class Capability:
    name: str
    description: str
    keywords: list[str]
    mcp: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    search: list[str] = field(default_factory=list)  # queries for skills.sh / the MCP registry
    requires: dict = field(default_factory=dict)  # evidence teardown insists on (evidence.py)
    review: str = ""  # what an independent critic should look at for this capability
    exclude: list[str] = field(default_factory=list)  # phrases whose words do not count ("standard library")
    # the agent itself has to see and operate something live (a page, an app): a script written blind is no
    # substitute, so the brief covers it with an MCP server
    interactive: bool = False


@dataclass
class Catalog:
    capabilities: dict[str, Capability]
    mcp_servers: dict[str, dict]
    trusted_skill_owners: set[str]
    trusted_mcp_publishers: set[str]
    trusted_mcp_namespaces: dict[str, str] = field(default_factory=dict)  # DNS namespace -> trusted publisher

    @classmethod
    def load(cls) -> "Catalog":
        raw = json.loads(resources.files("autoharness").joinpath("data/catalog.json").read_text("utf-8"))
        caps = {
            name: Capability(name=name, description=c["description"],
                             keywords=c["keywords"] + lang.for_capability("keywords", name),
                             mcp=c.get("mcp", []), skills=c.get("skills", []), search=c.get("search", []), requires=c.get("requires", {}), review=c.get("review", ""),
                             interactive=c.get("interactive", False),
                             exclude=c.get("exclude", []) + lang.for_capability("exclude", name))
            for name, c in raw["capabilities"].items()
        }
        return cls(caps, raw["mcp_servers"], set(raw["trusted_skill_owners"]),
                   set(raw.get("trusted_mcp_publishers", [])), raw.get("trusted_mcp_namespaces", {}))

    def classify(self, task: str) -> list[tuple[Capability, list[str]]]:
        """Return capabilities whose keywords appear in the task, strongest first.

        This is only a hint for the agent; the agent does the real reasoning
        about which capabilities a task needs.
        """
        task_words = text.words(task)
        if URL.search(task):
            task_words.append("url")  # a site or page named in the task is something to read, not recall
        hits = []
        for cap in self.capabilities.values():
            words = text.without(task_words, cap.exclude)
            matched = [k for k in cap.keywords if text.matches(k, words)]
            if matched:
                hits.append((cap, matched))
        hits.sort(key=lambda h: len(h[1]), reverse=True)
        return hits


_LOCAL_SCOPE = re.compile(
    r"\b(?:local files only|only local files|offline only|no network(?: access)?|"
    r"without network|without internet|только локальн\w* файл\w*|без доступа к сети|без интернета)\b", re.I)
_EXTERNAL_WORK = re.compile(
    r"\b(?:latest|online|web search|browse|search the web|external sources|current documentation|"
    r"production|deploy|security|credentials|в интернете|актуальн\w*|безопасност\w*)\b", re.I)


def local_preparation(task: str, classified: list[tuple[Capability, list[str]]]) -> bool:
    """Offer a shorter brief only for explicitly bounded work with no specialist gates."""
    if not _LOCAL_SCOPE.search(task) or URL.search(task) or _EXTERNAL_WORK.search(task):
        return False
    for cap, hits in classified:
        if cap.requires or cap.interactive:
            return False
        if cap.name == "library-docs" and hits == ["docs"] and re.search(r"\bdocs[/\\]", task, re.I):
            continue
        if cap.name not in {"debugging", "testing"}:
            return False
    return True
