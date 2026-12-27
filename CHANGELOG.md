# Changelog

All notable changes to AutoHarness are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.5.0] - 2026-12-27

### Added
- **vctx Lossless Demand Paging & KV-Cache Break-Even** (`compression.py`, `context_pruning.py`, `gateway.py`):
  - Content-addressed `save_ref`/`read_ref` with strict `REF_ID_RE` (`^ref_[0-9a-f]{12}$`), streaming bounded line reads (`_MAX_REF_LINES = 500`), and atomic locked writes under `.autoharness/refs/`.
  - Registered `harness_read_ref` MCP gateway tool (appended after `harness_elicit` for tool-prefix cache stability) with strict boundary validation and `ValueError`/`TypeError` handling.
  - Added `evaluate_compaction_breakeven` (cloud $R \cdot c \cdot B > (w - c) \cdot S$ with 85% hard context guard, local 65% high-water mark) and optional deferred compaction preserving KV prefix cache.
- **Over-Compliance & Silent Deletion Sentinel** (`evidence.py`, `lessons.py`, `commands/lifecycle.py`):
  - Zero-token detection in `analyze_diff_residue` for unrequested removals of test functions, assertions, module-level public symbols, bulk data/fixture shrinkage, and full-file deletions (`+++ /dev/null`) without altering `residue_count`, surfaced in `add_diff` and `critic_prompt`.
  - Project-scoped `lessons.relevant` with `_GENERIC_STEMS` noise filtering and skipping `insights` in `--mode light`.

### Fixed
- Fixed `context_pruning.compact_session_transcript` key mismatch (`compressed` → `compressed_text`).
- Windows & agent hardening: forward slashes in Windows hook command paths (`851425f`), Windows inline Python assertion preservation (`a7b3716`), AST docstring literal escaping (`f0082d1`), Antigravity `ANTIGRAVITY_CONVERSATION_ID` detection (`2972433`), `brief --patch` verification-kind replacement (`4b477a9`), and Codex shell hook parsing backport (`50c7452`).

## [1.4.0] - 2026-12-15

### Added
- **Opt-In Quality Controls, Adaptive Scope & Recovery** (`blind.py`, `probes.py`, `recovery.py`, `scope.py`, `docs/QUALITY_CONTROLS.md`):
  - Blind paired evaluation (`blind.py`), runtime probes (`probes.py`), crash recovery (`recovery.py`), and explicit local scope adaptation (`scope.py`) with Windows inline Python verification support.
- **Auto QA Core Hardening & UI Anti-Slop (#52, #53, #55)**:
  - `stencil.detect_ui_slop` (`stencil.py`, `evidence.py`): stdlib-only UI Anti-Slop audit for `.html`/`.htm`/`.css`/`.tsx`/`.jsx`/`.vue`/`.svelte` with 512 KB bounded reads (`_scan_ui_slop_file`), explicit `OSError` reporting, and surfacing in both `evidence.add` (`ui_slop` / `ui_slop_error`) and `evidence.critic_prompt`.
  - `verification.GUIDES["browser"]` (`verification.py`): stricter browser E2E QA gates requiring 0 `console` errors/`pageerror`, 0 HTTP `>= 500` responses, post-action state assertions, and resilient `get_by_role`/`get_by_test_id` locators.
  - `runs.py` (`_is_shallow_expression`, `_evaluate_ast_substance`): detects bare `mock.called`/`call_count` (including constant comparisons such as `assert m.called is True`), zero-arg `assert_called()`/`assert_called_once()`, and `time.sleep()`/`sleep()` inside verify commands.
- **Ontology & RepoIntegrity Checks (#56, #57)**:
  - `ontology.validate_docs_integrity` (`ontology.py`, `cli.py`): `autoharness ontology check --docs` validates relative `.md` links outside code blocks, zero-orphan `README.md` subdirectory indexes, and YAML frontmatter.
  - `codemap.detect_repo_integrity` (`codemap.py`, `cli.py`): `autoharness codemap --check-integrity` scans test sources (`.py`, `.java`, `.kt`, `.ts`, `.tsx`, `.js`, `.jsx`) for raw `time.sleep`/`Thread.sleep`/`waitForTimeout`, unreasoned `@pytest.mark.skip`/`@Disabled`/`test.skip`, hardcoded non-local env URLs, and potential hardcoded secrets.
- **2026 Trusted Registries & Component Coverage (#43–#51)**:
  - Added `nvidia/skills` and `docker/mcp-registry` to discovery/trust pipelines (`registry.py`, `trust.py`, `commands/discovery.py`) along with `evals.py` and `evidence.check_component_coverage` hardening.

## [1.3.0] - 2026-12-12

Major release focused on verification speed, token economy, stagnation prevention, and crash-safe task recovery (F1–F7, Q1):

### Added
- **Multi-Target Verification & Fail-Closed Run Memoization** (`runs.py`, `cli.py`):
  - Comma-separated `--for B1,B2,E1` targets in `autoharness verify run` via `parse_purposes`.
  - Input-bounded run memoization (`find_memoized_run`, `has_external_path_reference`) reusing identical passed runs on matching `tree_state` and `inputs_digest` (bypassed with `--no-cache`).
- **Critic Payload Diet & KV-Cache Prefix Pinning** (`evidence.py`):
  - `latest_by_slot` deduplication for `component`, `facts`, and `stencil` evidence, plus compact `summarize_stencil_for_critic` (≤35 lines) and stable prefix ordering in `critic_prompt`.
- **Incremental Brief Patching & Tier-0 AST Contradiction Gate** (`commands/briefing.py`, `evidence.py`, `cli.py`):
  - `autoharness brief --patch` (`_merge_brief_draft`) for incremental updates and draft recovery on validation failure.
  - Unicode/Cyrillic stopword-aware `_normalize_constraint_tokens` and `verify_brief_code_consistency` blocking imports of packages marked `skip` in the brief.
- **Local-First Init & 24h Discovery TTL Cache** (`commands/discovery.py`, `commands/lifecycle.py`):
  - `should_skip_remote_discovery` fast-path when local skills or built-in MCP servers already cover domains.
  - 24-hour file cache (`_read_discovery_cache` / `_write_discovery_cache`), `trust >= 40` filtering, and ASCII query canonicalization.
- **GoodCodeBench AST Maintainability & Anti-Hack Sentinel** (`codemap.py`, `runs.py`, `evidence.py`):
  - `analyze_maintainability` detecting `OVERSIZED_FUNCTION` and `EXCESSIVE_NESTING`, surfaced in `evidence diff` and `critic_prompt`.
  - Constant-only comparison detection (`assert 1 == 1`) in `_is_shallow_expression`.
- **Stagnation Detector, Early Pivot & Tabu Memory** (`runs.py`, `evidence.py`, `commands/lifecycle.py`):
  - `compute_failure_signature` and `detect_run_stagnation` flagging consecutive identical failures per `--for` target in `verify run`.
  - `zero_gain_early_pivot` on critic round `>= 2` without coverage gain, persisting deduplicated `tabu_approaches` (capped at 12) and surfacing `Tabu Approaches` in `critic_prompt`.
- **Harness-Tax Scorecard & Tiered Reviewer Routing** (`telemetry.py`, `reviewers.py`, `config.py`, `commands/reviews.py`, `commands/tools.py`):
  - `compute_harness_tax` (wall-clock, CLI calls/errors/seconds, verify/memoized runs, critic rounds, est. prompt tokens) surfaced in `status`, `teardown`, and `telemetry.summary`.
  - `fast_reviewer_model` / `frontier_reviewer_model` config settings with `select_reviewer_tier`, `resolve_reviewer_model`, and `invoke_run` routing `vet` and round-1 `critic` to `fast` and subsequent/arbiter rounds to `frontier` while preserving 6-arg mock compatibility.
- **Per-Task `scratch/` Quarantine, `salvage` & Component Composition** (`commands/lifecycle.py`, `cli.py`, `evidence.py`):
  - `cmd_init` isolates `.autoharness/tasks/<id>/scratch/` in both `light` and `full` modes.
  - `autoharness salvage [task_id] [--force]` safely recovers stale/interrupted tasks under `transactions.locked`, extracts hindsight lessons, and clears `.autoharness/active`.
  - `check_component_composition` verifies AST `ImportFrom` interfaces across isolated Python `component` files (including `AnnAssign` exports).
- **Post-Verification Diff Minimization (DRA)** (`evidence.py`): `analyze_diff_residue` integrated into `add_diff` to detect residual debug prints, unused edits, and whitespace-only diffs.
- **Deterministic Git Worktree Hygiene** (`swarm.py`, `commands/lifecycle.py`): `cleanup_stale_worktrees` invoked automatically during `teardown`.
- **Structural Shell/Bash & DB Risk Analysis** (`consequence.py`): structural command analysis and reversibility tiering integrated into `hooks.py` and `gateway.py`.
- **Hindsight Replay & Failure Capture** (`lessons.py`, `sentinel.py`, `runs.py`, `commands/lifecycle.py`): `capture_failure_context` on failed `verify run` executions, enriched `friction` reports, and `extract_hindsight_lessons` surfaced at `teardown`.
- **Offline Run History Pruning** (`context_pruning.py`, `runs.py`): `prune_stale_runs` included in `runs.summary` to fold older runs into compact summaries.
- **Deterministic Skill & Step Enforcement** (`sentinel.py`, `commands/briefing.py`): `detect_required_capabilities` and `enforce_required_steps` integrated into `cmd_brief`.
- **State-Bound Verification Receipts & Visual Artifact Critic** (`evidence.py`, `verification.py`): `compute_inputs_digest`, `verify_state_bound_receipt`, and `verify_visual_artifact` wired into `evidence.add` for `.svg`/`.png` deliverables.
- **Closed-Loop QA Handoff Packet** (`reviewers.py`, `evidence.py`): `build_qa_handoff_packet` attached to `critic_prompt` outputs.
- **Non-Git Workspace File Rewind** (`transactions.py`, `cli.py`, `commands/subsystems.py`): `snapshot_files`, `list_snapshots`, `rewind_snapshot`, and `autoharness rewind [snapshot|list|apply]` CLI subcommand with directory and path-escape guards.
- **SQLite Durable Checkpoints & 16x9 Stencil Convergence** (`drive.py`, `stencil.py`): `CheckpointStore` with `VALID_CHECKPOINT_TRANSITIONS` and `check_convergence_regression`; `grid_16x9` extraction and `compute_grid_convergence`.
- **AST Blast-Radius, ThreatDefence Signatures & Boundary Contracts** (`consequence.py`, `swarm.py`): `compute_ast_blast_radius` (with relative import resolution), `scan_agent_threat_signatures` (`AGENTIC_THREAT_SIGNATURES`), and `validate_boundary_contracts`.
- **Skill ROI Telemetry** (`telemetry.py`, `lessons.py`): `compute_skill_roi` and `skill_roi_recommendations` correlating task pass rates with `outcomes.json` and `insights.json`.
- **Lazy Skills over MCP & Elicitation Protocol** (`gateway.py`): `harness_skills_list`, `harness_skill_load`, and `harness_elicit` (`elicitation/create` round-trip and capability tracking).

### Fixed
- **Stencil Image Contour Extraction** (`stencil.py`):
  - Decode image files via `np.fromfile` + `cv2.imdecode` so non-ASCII/Cyrillic paths on Windows load reliably.
  - Iterate all Python interpreters on `PATH` and `sys.base_prefix`, skipping interpreters that lack `cv2`/`PIL` or return errors, and refuse to save broken `{"error": ...}` stencil files.

## [1.2.0] - 2026-11-22

Comprehensive architectural update integrating major industry patterns and companion spec-driven toolchain compatibility:

### Added
- **Git Worktree Concurrency Isolation** (`autoharness swarm`):
  - Ephemeral detached HEAD worktrees (`git worktree add --detach <wt_dir> HEAD`) for parallel subagents.
  - Deterministic merging of worker artifacts back into the primary workspace (`merge_worktree_artifacts`).
  - Automatic worktree pruning and cleanup with fallback safety.
- **Intent Lease & Receipt-Gated Completion** (`autoharness swarm leases`, `receipts`):
  - Collision-safe path leases with TTL expiration and atomic state locking (`IntentLeaseManager`).
  - Cryptographically signed completion receipts using SHA-256 artifact hashes (`issue_completion_receipt`, `verify_completion_receipt`).
  - CLI subcommands `autoharness swarm leases` and `autoharness swarm receipts`.
- **Clawvet-Style Offline AST Security Gatekeeper** (`autoharness vet`):
  - Deep syntax analysis detecting code execution (`eval`, `exec`, `__import__`, `subprocess(shell=True)`), credential exfiltration (`.env`, `.ssh/id_rsa`, `.aws`), and obfuscation patterns without external dependencies.
  - Integrated into skill installation and MCP vetting with severity ratings (`clean`, `warning`, `critical`).
- **In-Process AI Gateway Circuit Breaker** (`autoharness gateway circuit`):
  - Cascading failure protection for MCP tools with state transitions (`CLOSED`, `OPEN`, `HALF_OPEN`), cooldown recovery, and fallback execution.
  - Thread-safe LRU cache with TTL expiration (`LRUTtlCache`).
- **Machine-Native DOM & SVG Perception** (`autoharness stencil`):
  - Structural DOM element parsing, interactive control discovery, accessibility scoring (0.0-1.0), and semantic landmark recognition without vision models.
  - Automatic detection of a11y violations (`IMG_MISSING_ALT`, `HEADING_HIERARCHY_SKIP`).
- **Perplexity-Style Multiagent Peer Challenge** (`autoharness review`):
  - Two-sided arbitration between critic claims and author code evidence (`create_peer_challenge`).
  - Consensus synthesis determining whether claims are `overruled`, `compromise`, or `upheld` (`synthesize_peer_resolution`).
- **Sentinel TDD Red/Green Phase Enforcement** (`autoharness sentinel`):
  - Automatic verification that bugfix tests fail cleanly (RED phase) before implementation is accepted.
  - Automated confirmation that implementation resolves failing baseline to passing (GREEN phase).
- **keyshroud Dynamic Secret Masking** (`autoharness/secrets.py`):
  - Zero-dependency regex redactor sanitizing OpenAI, Anthropic, GitHub, Google API Keys (`AIzaSy...`), JWTs, AWS credentials, and Git URL tokens from tool outputs and logs.
  - Recursive dictionary sanitizer (`mask_dict`).
- **Session Telemetry & Swarm DAG Metrics** (`autoharness/telemetry.py`):
  - Topological depth calculation (`dag_depth`), task completion ratios, and receipt counters.
- **OpenSpec Spec-Driven Development Compatibility Bridge** (`autoharness openspec`):
  - Native coexistence with OpenSpec companion CLI and `/opsx:*` slash commands (`explore`, `propose`, `apply`, `update`, `sync`, `archive`, `new`, `continue`, `ff`, `verify`).
  - Pre-tool hook whitelisting allowing early artifact creation (`openspec/`, `proposal.md`, `specs/`, `design.md`, `tasks.md`).
  - Bidirectional task synchronization from `tasks.md` into AutoHarness followups (`autoharness openspec sync`).

### Fixed
- Fixed directory scanning in `list_swarm_plans()` to ignore non-dict JSON files like `leases.json`.
- Fixed dictionary argument handling in `synthesize_peer_resolution()` and added missing `json` import in `reviewers.py`.
- Fixed zero-check accessibility score calculation in `extract_dom_perception()` for clean vector SVG files.

## [1.1.0] - 2026-11-21

- Version synchronization across package distribution and agent configurations.



Major milestone release achieving full autonomous agentic engineering readiness (Agentic Readiness Index: 91.1%, Grade A+).

### Added
- **GitHub Update Checker and Self-Updater** (`autoharness update`):
  - GitHub Releases API integration with fallback to raw repository configuration.
  - Zero-runtime-dependency update check and automated self-update via `uv tool` or `pip`.
  - Gateway MCP tool `harness_update_check` for autonomous agents.
- **Continuous Autonomy Self-Driving Loop** (`autoharness drive`):
  - Priority queue scheduling over open followups backlog with configurable iteration budget.
  - Pre-flight and post-flight regression sentinel verification with automatic rollback (`git restore` and `git clean`).
  - Fallback Multi-Agent Swarm DAG backlog executor.
  - MCP tools `harness_drive_status` and `harness_drive_run`.
- **LEANN Vector Compact Embeddings & Hybrid Search** (`autoharness memory`):
  - Pure Python standard library selective-recomputation vector search with sub-sampled bag-of-words projection and cosine similarity.
  - Reciprocal Rank Fusion (RRF) combining BM25 full-text keyword ranking and dense vector similarity.
- **Multi-Agent DAG Swarm Orchestration** (`autoharness swarm`):
  - Directed Acyclic Graph (DAG) task scheduling via standard library `graphlib.TopologicalSorter`.
  - Concurrent worker pool execution with role-based isolation (researcher, coder, verifier, critic).
  - Hard verification gates blocking downstream dependents on failure.
- **AST Structural Symbol Indexing** (`autoharness codemap`):
  - Fast AST tree parser mapping classes, methods, async functions, decorators, and signatures without external dependencies.
  - MCP meta-tool `harness_codemap` and CLI `autoharness codemap`.
- **In-Process SQLite FTS5 Persistent Memory** (`autoharness memory`):
  - Crash-proof SQLite database with atomic indexing of rulings, lessons, reviews, and followups.
- **Code Mode Gateway Sandbox** (`harness_execute`, `harness_search`):
  - Dynamic TypeScript type definitions (`.d.ts`) generation from MCP schemas.
  - Isolated subprocess execution sandbox with stdout/stderr capture and resource limits.

## [0.1.0] - 2026-10-27

The first public version.

### The procedure

- `init` with `light`, `full`, `reviewed` and `auto` modes; a task that needs any catalog capability
  is raised from `light` to `full`.
- A brief before the work: the quality bar, the areas of know-how (each searched and covered by a
  found or created skill), the method from cited sources, the missing inputs, the user's constraints
  quoted verbatim, the open choices settled by what the person who asked would expect, and the checks.
- Evidence: the reference itself, facts measured from it before the first result, whole results and
  close-ups, the working-tree diff for code.
- `verify run`: autoharness runs a check itself; the exit code decides, and a run goes stale when the
  code changes.
- Independent review: a fresh critic (or `critic --run claude|codex|agy`) with a one-time `ANSWER-ID`,
  item-by-item coverage of the brief, blind A/B comparison for visual work, an optional code-quality
  reviewer (`--review pair`), disputes ruled by a fresh critic, rulings that later tasks respect.
- Guards against loops: a change of approach, an arbiter with a measurable check, then the user.
- Learning: skills the agent writes and saves to a local library, recipes that rerun their queries,
  lessons from friction.
- `skill test`: fresh agents do 1-3 realistic tasks with a new skill and without it, and a blind judge
  compares each pair. `skill new` explains how to write a skill that gets opened and followed, and
  `skill save` warns when a skill was never tested, lost its test, or its description retells the steps.

- The project's journal: when a project keeps one (`JOURNAL.md`, or the `journal` setting; `off`
  turns it off), a task is not done until it adds an entry. `autoharness journal` drafts it from the
  task's record (goal, checks, lessons, sources) in the journal's own heading, date format and order;
  a remark too short to be an entry does not count, and in light mode a missing one only warns.

### Tools and trust

- Discovery in Anthropic's plugin marketplace, the official MCP registry and skills.sh, with trust
  scores; a curated catalog of capabilities and trusted publishers.
- Static scanning of skills before they reach the project; vetting of candidates against the user's
  constraints by an independent reviewer.
- The gateway: MCP servers added during a task work without restarting the agent; per-machine approval
  of a committed `gateway.json`; a minimal, secret-free environment for local servers;
  `allowed_hosts` for remote ones.
- Signed task records (HMAC, the key outside the project); a change journal so only what autoharness
  installed is removed.

### Agents and languages

- Adapters for Claude Code, Codex CLI, Gemini CLI, Antigravity CLI, Qwen Code, GigaCode and Strands.
- A hook for Claude Code and Antigravity CLI that keeps write tools closed until the brief, stops
  identical-call loops, keeps tools away from the task records and the key, and lets a reviewer
  subagent read without taking the task over.
- Language files (`data/lang/<code>.json`): tasks are understood in English and Russian, and a
  language is added without code changes.

### Fixed

- A skill an earlier task kept in the project covers a later task's areas (`skill <name>` in the
  brief); naming it in `--gaps` again is refused at once with what to do instead, and `skill new`
  says to edit it in place. Before, the brief refused it as a cover, `skill new` refused to make it,
  and teardown waited for it to be created, with no way out.
- A notification the agent's harness sends as a prompt (`<task-notification>`, `<system-reminder>`)
  is not recorded as the user's message: it no longer counts as a lesson, nor as the user's word
  that `teardown --accepted` waits for.
