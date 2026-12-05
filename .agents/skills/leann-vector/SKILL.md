---
name: leann-vector
description: Use when maintaining AutoHarness lexical feature hashing and SQLite hybrid retrieval.
---

# Lexical feature hashing

The historical skill name is retained for compatibility. `src/autoharness/vector.py`
is not a LEANN implementation and does not provide learned semantic embeddings.
It hashes normalized words and character 3/4-grams into 256 signed buckets,
L2-normalizes them, and stores each vector as a 1024-byte float32 blob in
`.autoharness/memory.db`. Hash collisions are expected. Cosine search scans all
candidate vectors; hybrid search fuses this ranking with FTS5 BM25 through RRF.

Use `sync_memory_vectors` to refresh missing or stale vectors. Keep indexing and
memory document writes transactionally consistent. Do not promise synonym matching,
nearest-neighbor graph indexing, quantization, or percentage storage savings.

Verify normalization, deterministic hashing, binary round trips, lexical ranking,
kind filtering, stale-vector synchronization, and rollback behavior using real SQLite fixtures.
