"""SQLite schema and lexical reads shared by memory indexing and vector retrieval."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_docs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    title TEXT,
    content TEXT NOT NULL,
    metadata TEXT,
    updated_at REAL NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    title,
    content,
    content='memory_docs',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS memory_docs_ai AFTER INSERT ON memory_docs BEGIN
    INSERT INTO memory_fts(rowid, title, content) VALUES (new.rowid, new.title, new.content);
END;

CREATE TRIGGER IF NOT EXISTS memory_docs_ad AFTER DELETE ON memory_docs BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, title, content) VALUES('delete', old.rowid, old.title, old.content);
END;

CREATE TRIGGER IF NOT EXISTS memory_docs_au AFTER UPDATE ON memory_docs BEGIN
    INSERT INTO memory_fts(memory_fts, rowid, title, content) VALUES('delete', old.rowid, old.title, old.content);
    INSERT INTO memory_fts(rowid, title, content) VALUES (new.rowid, new.title, new.content);
END;
"""


def get_memory_db(project_root: Path) -> sqlite3.Connection:
    """Connect to or initialize the SQLite memory database in .autoharness/memory.db."""
    state_dir = project_root / ".autoharness"
    state_dir.mkdir(parents=True, exist_ok=True)
    db_path = state_dir / "memory.db"
    con = sqlite3.connect(str(db_path), timeout=30.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout = 5000")
    con.execute("PRAGMA journal_mode = WAL")
    with con:
        con.executescript(SCHEMA)
    return con


def search_memory(
    con: sqlite3.Connection,
    query: str,
    kind: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Search memory using FTS5 with BM25 ranking.

    Returns list of dicts with match details, BM25 score, and contextual snippets.
    """
    if not query or not query.strip():
        return []

    # Format tokens for FTS5 prefix/match queries safely
    tokens = re.findall(r'[\w\u0400-\u04FF]+', query.strip())
    if not tokens:
        return []
    fts_query = " ".join(f'"{t}"*' for t in tokens)

    cur = con.cursor()
    if kind and kind != "all":
        sql = """
            SELECT d.id, d.kind, d.source, d.title, d.content, d.metadata, d.updated_at,
                   bm25(memory_fts) as rank
            FROM memory_fts f
            JOIN memory_docs d ON f.rowid = d.rowid
            WHERE memory_fts MATCH ? AND d.kind = ?
            ORDER BY rank
            LIMIT ?
        """
        params: tuple[Any, ...] = (fts_query, kind, limit)
    else:
        sql = """
            SELECT d.id, d.kind, d.source, d.title, d.content, d.metadata, d.updated_at,
                   bm25(memory_fts) as rank
            FROM memory_fts f
            JOIN memory_docs d ON f.rowid = d.rowid
            WHERE memory_fts MATCH ?
            ORDER BY rank
            LIMIT ?
        """
        params = (fts_query, limit)

    try:
        rows = cur.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        # Fallback to simple LIKE if FTS expression has syntax peculiarities
        fallback_sql = """
            SELECT id, kind, source, title, content, metadata, updated_at, 0.0 as rank
            FROM memory_docs
            WHERE (lower(title) LIKE ? OR lower(content) LIKE ?)
        """
        param_str = f"%{query.lower()}%"
        if kind and kind != "all":
            fallback_sql += " AND kind = ? LIMIT ?"
            rows = cur.execute(fallback_sql, (param_str, param_str, kind, limit)).fetchall()
        else:
            fallback_sql += " LIMIT ?"
            rows = cur.execute(fallback_sql, (param_str, param_str, limit)).fetchall()

    results = []
    for r in rows:
        meta = json.loads(r["metadata"]) if r["metadata"] else {}
        results.append({
            "id": r["id"],
            "kind": r["kind"],
            "source": r["source"],
            "title": r["title"] or "",
            "content": r["content"],
            "metadata": meta,
            "updated_at": r["updated_at"],
            "score": round(float(r["rank"]), 4),
        })
    return results


