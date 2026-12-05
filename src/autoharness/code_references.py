"""Extract workspace paths and Python symbols from prose and source files."""
from __future__ import annotations

import ast
import keyword
import re
from pathlib import Path
from typing import Any

PATH_PATTERN = re.compile(
    r'(?<![/\w\.-])(?:[a-zA-Z0-9_.-]+[/\\])+[a-zA-Z0-9_.-]+\.(?:py|json|md|yaml|yml|toml|txt|sh|bat|ps1|ts|js|html|css|sql)(?![/\w\.-])'
)

PROSE_SYMBOLS = set(keyword.kwlist) | {
    "has", "have", "had", "was", "were", "been", "be", "do", "does", "did",
    "used", "removed", "added", "deleted", "fixed", "called", "defined",
    "created", "modified", "passed", "failed", "named", "found", "seen",
    "taken", "given", "run", "runs", "set", "sets", "like", "such", "well",
    "here", "then", "when", "what", "which", "where", "with", "both", "each",
    "methods", "functions", "classes", "definitions", "symbols", "modules",
}


def extract_code_references(
    content: str,
    metadata: dict[str, Any] | None = None,
) -> tuple[set[str], set[str]]:
    """Extract referenced file paths and code symbols from memory content and metadata."""
    paths: set[str] = set()
    symbols: set[str] = set()

    meta = metadata or {}
    for key in ("file", "path"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            clean = val.strip().replace("\\", "/").strip("`'\"()[],;:")
            # Do not treat review artifact names as workspace files
            if clean and not clean.startswith("critic-"):
                paths.add(clean)

    for key in ("symbol", "symbols", "function", "class", "method"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            symbols.add(val.strip().strip("`'\"()[],;:"))
        elif isinstance(val, list):
            for s in val:
                if isinstance(s, str) and s.strip():
                    symbols.add(s.strip().strip("`'\"()[],;:"))

    # Extract paths from content
    for m in PATH_PATTERN.finditer(content):
        raw = m.group(0).strip("`'\"()[],;:")
        if not raw.startswith(("http:", "https:", "ftp:", "file:")):
            paths.add(raw.replace("\\", "/"))

    # Extract explicit def / class / function references from content (strictly backticked identifiers)
    for m in re.finditer(r'(?:def|class|function|method)\s+`([a-zA-Z_]\w*)`', content):
        sym = m.group(1)
        if len(sym) >= 2 and sym.lower() not in PROSE_SYMBOLS:
            symbols.add(sym)

    return paths, symbols


def collect_file_ast_symbols(file_path: Path) -> set[str]:
    """Parse a Python source file and extract function, class, and assignment symbol names."""
    if not file_path.is_file() or file_path.suffix != ".py":
        return set()
    try:
        source = file_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source, filename=str(file_path))
    except (SyntaxError, OSError):
        return set()

    symbols = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    symbols.add(target.id)
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name):
                symbols.add(node.target.id)
    return symbols


