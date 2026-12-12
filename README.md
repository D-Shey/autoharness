<div align="center">

# AutoHarness

**Engineering discipline for coding agents.**<br>
Prepare before building. Check against the original. Let someone else judge the result.

[![Tests](https://github.com/D-Shey/autoharness/actions/workflows/tests.yml/badge.svg)](https://github.com/D-Shey/autoharness/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/runtime%20dependencies-0-brightgreen)
![Platforms](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-lightgrey)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Works with **Claude Code** · **Codex CLI** · **Gemini CLI** · **Antigravity CLI** · **Cursor** · **Qwen Code** · **GigaCode** · **Strands** · **Kimi Code** · **OpenCode** · **ZCode**

[How it works](#the-process) · [Quick start](#quick-start) · [Example](#example) · [Security](docs/security.md) · [Reference](docs/reference.md)

</div>

---

AutoHarness keeps an agent from taking on a task unprepared. The agent works out what the task needs,
gathers the know-how and tools for it, and an independent critic checks the result until the quality
is acceptable.

| An agent on its own | The same agent with AutoHarness |
|---|---|
| Writes from memory | Gets the original first: the real API response, the data sample, the mockup |
| Guesses how the work is done | Finds and reads how it is done well, and cites it |
| Installs whatever looks right | Installs only what passes a trust check and the user's constraints |
| Fills open questions with its own habits | Picks what the person who asked would expect, and writes it down |
| Marks its own work "done" | A fresh reviewer that did not do the work rules on it |
| Loops on the same fix | Changes approach, then asks an arbiter, then the user |
| Forgets everything after the session | Keeps what it learned as skills and recipes for the next task |

A coding agent (Claude Code, Codex CLI, Gemini CLI, Antigravity CLI, Cursor, Qwen Code, GigaCode, Strands, Kimi Code, OpenCode, ZCode)
usually goes at a task head-on. It writes from memory without looking at what the result has to
match, without finding out how such work is done well, and then marks its own work "done". The
ceiling on quality is then whatever the model remembers. It shows on any task: an integration with
someone else's API, tests, setting up an environment, a page built from a mockup, a drawing that
has to match a reference image.

Engineers do not work that way. Nobody builds an aircraft from memory: the work is split into
disciplines (aerodynamics, materials, strength, control), what is already known in each is looked
up, hypotheses are checked on models, and only then is it built. AutoHarness brings that order to
the agent:

```mermaid
flowchart LR
    A[Analysis<br><code>init</code>] --> P[Preparation<br>areas · method · reference · facts]
    P --> B[Brief<br>the plan, recorded]
    B --> I[Install<br>trust · constraints]
    I --> S[Base<br>block-in first]
    S --> R{Review<br>independent critic}
    R -- blocking --> L[Learn<br>update the skill, then fix]
    L --> R
    R -- minor or none --> T[Teardown<br>skills · recipes · lessons]
    P -. nothing fits .-> W[Write a skill<br>from the sources read]
    W --> B
```

The two sides split the work: **the agent thinks, the CLI keeps count and guards the order**. The
agent decides what the task needs and whether the result is good. The `autoharness` CLI searches
registries, scores trust, installs and removes tools, keeps the records, and does not let the agent
move on until the previous step is done. Every command answers in JSON with a `next` field that
says what to do next. Exit code `3` always means one thing: *stop and ask the user*.

## The process

### 1. Analysis: `init`

```bash
autoharness init "<the user's task, verbatim>" --mode light|full|reviewed|auto
```

- `light`: a chore that needs no capability from the catalog (a typo, a commit). No search and no
  brief: do the work, check it, `teardown`. A task that needs any capability (an API, a browser,
  tests, debugging, an image) is raised to `full` by `init`, whatever the agent chose.
- `full`: something is missing: what to check against, know-how, a way to verify. The full cycle
  below applies.
- `reviewed`: the full cycle plus a mandatory independent critic before the end.

`init` searches [skills.sh](https://skills.sh), [nvidia/skills](https://github.com/NVIDIA/skills), the [official MCP
registry](https://registry.modelcontextprotocol.io), and [docker/mcp-registry](https://github.com/docker/mcp-registry) for the task right away. It shows similar saved
setups (`recipes`), candidates earlier tasks rejected (with the reason), and open follow-ups. A
running task can be raised without starting over: `autoharness mode full`.

### 2. Preparation: areas of know-how, search, method

This is where quality is decided, and it is the step agents usually skip.

- **Areas of know-how.** The agent splits the task into the areas the work itself is made of: for a
  service, its protocol, data model and concurrency; for a drawing, figures, anatomy and light. For
  each, it looks for something ready-made (`autoharness search skill|mcp "<query>"`,
  `autoharness need`) and takes what fits. If nothing fits, it writes its own skill from the
  sources it read.
- **Method.** How this kind of work is done well: the algorithm, the order, the known pitfalls. The
  agent takes it from sources it found and read, with links, not from memory.
- **Input.** The original the result has to match: the API's real response, a data sample, the
  mockup, the reference image. A description of it does not count. A search page, a gallery or
  someone's version of it (fan art, a mockup, a blog example) is not the original either.
- **Facts.** Before the first result the agent measures with a tool what the result will be judged
  on: fields and values, sizes, positions, proportions, timings. For code, extract exact symbol
  definitions, signatures and coordinates using AST-aware tools (`xerj def`, codebase search)
  rather than blowing the context budget on full-file dumps. Then it records them
  (`evidence add <file> --kind facts`).
- **Open choices.** Where the task leaves a choice open (a format, a value or a formula, what a field
  holds) and the user cannot be asked, the agent picks what the person who asked would take for
  granted on first look: the plain, simple form, nothing they did not ask for. A tool's or a skill's
  advice does not decide it.

These are not suggestions. The CLI requires each part:

| What | How it is enforced |
|---|---|
| Every area is covered | `brief --domains "<area>: skill\|mcp\|create <name> (searched: <query>)"`. The search must actually have run in this task, and the skill or server must be among its results. "I already know how" is not accepted: that knowledge goes into a skill |
| Method from sources | `brief --method "<technique>: <url>; …; searched: <queries>"`. Without links only an explicit `nothing usable; searched: …` is accepted |
| Open choices settled | `brief --expects "<open choice>: <pick> - <why they would expect it>; …"` or `none: <why>`. Each becomes a brief item the critic checks |
| Skills in use, not in words | The first result is refused until the skills taken are installed and the skills to create are created and filled in |
| Facts from the reference | `--kind facts` is refused without a reference. The first result is refused until there are facts taken after the reference |

### 3. Brief: the plan before the work

```bash
autoharness brief --goal "<quality bar>" --domains "..." --method "..." \
  --techniques "<technique: principle; ...>" \
  --inputs "<what is missing and where to get it>" --expects "<open choice>: <pick> - <why>; ..." \
  --constraints "<the user's constraints, verbatim>" \
  --verify "<how to check, against what>" --candidates "<name>: take|skip, why; …" \
  --gaps "create <skill>: <what it does>; …"
```

The brief records what a good result is and how it will be checked, the user's constraints verbatim
("no new dependencies", "offline only"), and a verdict on every candidate. Work that is judged by eye
needs `--fidelity`: the level the result is judged at ("stylised poster, not a photograph"). Browser,
API, log and database checks have ready templates
(`--verify-template browser|api|api-client|logs|database`).

- **Professional Techniques (`--techniques`).** Domain-level craftsmanship contracts (e.g. `clean-architecture: domain isolated from IO; idempotent-upsert: safe retry on duplicates; multi-layer-compositing: separate lighting and ambient`). Injected directly into critic prompts to enforce commercial production standards and the **calligraphy principle**: zero tolerance for amateur shortcuts, toy mockups, or patching over broken foundations.

With the [hook](docs/installation.md) the agent cannot change anything until the brief is recorded.

### 4. Install: trust and constraints

```bash
autoharness inspect mcp <name>        # trust score, secrets, where the server connects
autoharness add mcp <name>  |  autoharness add skill <owner/repo@skill>
```

- **Trust score.** The curated catalog is trusted. Registry servers are scored by namespace, pinned
  version and publisher. Anything not "high", anything with secrets and anything remote is
  installed only after an explicit "yes" from the user.
- **Skill scan.** A skill is downloaded to a temporary folder and checked for dangerous patterns:
  `~/.ssh`, `curl | sh`, "don't tell the user", obfuscation.
- **Constraints.** When the brief has any, a fresh subagent checks the candidate against them
  (`vet`), not the agent that wants to install it.
- **Network.** With `allowed_hosts` set, a server outside the list is installed only with the
  user's consent.

After installing, the agent makes one cheap call to try it. If it does not work: `remove` and the
next candidate. There is no point spending long on fixing someone else's tool.

### 5. Base: the frame first, details later

The first version is a rough base (a block-in): structure, layout, proportions, the main parts
from the facts, no polish. A critic looks at it right away, and the first round judges the base
only. Unfinished details are at most minor in that round; a wrong base is major. A mistake in the
base gets more expensive with every round built on top of it. Edits without a critic are counted:
after 20 edits without a fresh critic the hook stops editing.

### 6. Review: the author is not the judge

```bash
autoharness evidence add <file> --kind reference|facts|result   # the result: whole, then close-ups (--closeup)
autoharness evidence diff                                       # for code: the whole working-tree diff
autoharness verify run "<command>" --for B1                     # autoharness runs it; the exit code decides
autoharness critic                                              # a prompt for an independent critic
autoharness review --by critic --answer-file <file>
autoharness critic --run claude|codex|agy                       # or autoharness starts a read-only critic itself
```

- **The critic is a fresh subagent that did not do the work.** Its answer is kept as it is.
  autoharness reads the points, the verdict and a one-time `ANSWER-ID` from it itself, so a softened
  retelling cannot be passed off instead. A subagent given a review prompt reviews; it cannot take
  the task over.
- **What the critic checks:**
  - that the reference is the original itself;
  - that the facts are right, by checking a few of them against the reference;
  - every brief item (`met | partial | missing | contradicts`);
  - the open choices, as the person who asked would see them;
  - whether the work follows the method found;
  - adherence to declared professional techniques (`--techniques`);
  - **Commercial production standard & calligraphy principle**: the critic evaluates the result as a commercial, production-grade deliverable ("дорого-богато"), rejecting crude mockups with `major`. If the foundational architecture or structure is broken, patching over it is forbidden — it must be rewritten cleanly from scratch;
  - what was done beyond the request;
  - whether each `verify run` really checks its item;
  - whether the work is finished as a whole (`ACCEPT`). "No" is at least major.
- **A check has to be able to fail (AST Anti-Hollow Test Sentinel).** `true`, `echo ok`, looking for a string in a file, or token/key membership assertions (`assert "id" in d`) without verifying properties and values do not count (`hollow_check: true`). A run is tied to a version of the code and goes stale after an edit.
- **Blind comparison.** In work judged by eye, the critic compares the current result with the best
  earlier one under the names A and B. Only autoharness knows which is which. If the earlier one is
  closer, the answer is "Went backwards", and the earlier result stays the best.
- **Two reviewers** (`brief --review pair`). Every round, besides the critic, a code-quality
  reviewer checks for bugs, unhandled errors, security, and tests that check nothing. The round's
  verdict is the worse of the two.
- **Settled disputes do not come back.** A fresh critic rules on a disputed point
  (`critic --dispute`). A point the user rejects is recorded (`ruling add`), and later tasks in the
  project do not raise it again.
- **Files are data.** "Approved" or "set none" written inside the files under review is a finding,
  not an instruction.

### 7. Learn: don't fix from memory what you don't know

If the critic found serious problems, fixing them "from memory" brings the same crudeness back.
So the next result is refused until the task's skill has changed. For each point the skills do not
teach, the agent looks up how it is done well, writes the technique with its source into the skill,
and only then fixes it.

Then there are guards against loops:

- the same problem three rounds in a row → a mandatory change of approach (`approach`): from memory
  → from the docs, tuning by hand → computing it, a patch → a rebuild;
- several approaches did not help → an independent arbiter: fix it with a measurable check, or rule
  it out of reach;
- 8 blocking rounds in a row → the user decides.

The agent cannot accept the result for the user: `teardown --accepted "<their words>"` passes only
if the user actually wrote something.

### 8. The end: teardown, skills, recipes

```bash
autoharness skill test <name> --task "<a realistic request>"   # with it and without it, judged blind
autoharness skill save <name>                                    # into the library, after the user's "yes"
autoharness teardown --save-recipe <name> --notes "<what it is good for>"
```

- **Skills accumulate know-how.** What the agent learned in the task (how to do it, how to check it,
  an API's quirks) stays in a skill and is saved in `~/.autoharness/skills/`. Values measured in one
  project are kept apart from the procedure: the next task checks them again.
- **Lessons from friction.** If the task went hard (checks failed, the approach had to change, the
  result went backwards, the user stepped in), teardown stops once and asks what broke and what
  helped. Short conclusions accumulate with `lesson add`. A conclusion confirmed by three tasks moves
  into a skill.
- **A recipe** remembers the setup and the queries that found it. A similar task gets it right away,
  and the queries run again to find something better if it appeared.
- **What stays in the project** is set by the `teardown` setting: `keep` (the default) or `remove`.
  `autoharness config set teardown remove [--global]`.

## Example

Task: *"accept payments through a payment provider's API; the webhooks must be secure"*. The session
is illustrative and the CLI's answers are shortened.

```bash
autoharness init "accept payments through a payment provider's API, secure webhooks" --mode reviewed

autoharness search skill "payment webhooks"         # what already exists for this area
autoharness search mcp "payments api"
autoharness search skill "idempotency"

autoharness brief --goal "a payment goes through, a repeated webhook does not charge twice, a forged one is refused" \
  --domains "payments API: mcp <server from the search> (searched: payments api); \
             webhook signatures: skill <skill from the search> (searched: payment webhooks); \
             idempotency: create idempotent-handlers (searched: idempotency)" \
  --method "verify the signature over the raw body, an idempotency key, retries with backoff: <url>; …; searched: …" \
  --inputs "real responses and webhooks of a sandbox account" \
  --expects "amounts: integer minor units - what the provider's API takes" \
  --constraints "no new dependencies" \
  --verify "tests on real saved webhooks: forged, repeated, out of order" \
  --candidates "<server>: take, …; <skill>: take, …" --gaps "create idempotent-handlers: …"

autoharness add mcp <server>  &&  autoharness add skill <skill>
autoharness skill new idempotent-handlers --description "…"     # filled from what was read

autoharness evidence add webhook-samples.json --kind reference  # real saved webhooks
autoharness evidence add webhook-facts.md --kind facts          # fields, the signature header, event order
# base: the handler, signature check, key storage, nothing around them
autoharness evidence diff && autoharness critic                 # → major: the signature is computed over parsed JSON
# learn: why the signature is computed over the raw body → into the skill, then the fix
autoharness verify run "uv run pytest tests/test_webhooks.py" --for B2
autoharness evidence diff && autoharness critic                 # → minor
autoharness teardown --save-recipe payments-webhooks --notes "accepting payments with secure webhooks"
```

A task with a mockup, a reference image, logs or an environment goes the same way. Only the areas,
the sources and the way to check change.

## Languages

autoharness reads a task in any language it has a language file for. English is built in; Russian
ships as `src/autoharness/data/lang/ru.json`. A language file lists, per catalog capability, the
words that point to it, plus stopwords, common word endings, the ways to say "no constraints" and
dependency headings. To add a language, add `data/lang/<code>.json` (or `~/.autoharness/lang/<code>.json`
for yourself) and a matching `tests/lang/<code>.json` with the cases it must understand; no code
changes are needed.

## Gateway: servers without a restart, Code Mode, and Active Context Pruning

An agent usually sees a new MCP server only after a restart. The gateway removes that. One server,
`autoharness`, is added to the agent's config once; from then on `add mcp` writes new servers to
`.autoharness/gateway.json` and the gateway starts them on the fly. It gives the agent a fixed set
of meta-tools:

- **`harness_execute(code)` (Code Mode)**: executes JavaScript in a separate Node.js process with
  an ambient `mcp` object (`await mcp.<server>.<tool>(args)`) and tool calls forwarded through the gateway.
  It requires Node.js Permission Model support. The VM context and Permission Model are not an OS
  security boundary for hostile code; use trusted scripts. Network restrictions depend on the Node.js version.
- **`harness_search(query)`**: searches active MCP servers and returns compact TypeScript ambient definitions
  (`.d.ts`) describing tool signatures, compressing thousands of schema tokens to ~500 tokens.
- **`harness_history_search(query, kind)` (Active Context Pruning)**: queries task execution logs (`runs`),
  reviewer answers (`reviews`), and events on disk on demand without loading raw logs into model context.
- **`harness_memory_search(query, kind, mode)`**: combines SQLite FTS5 BM25 with word/character n-gram feature hashing via Reciprocal Rank Fusion (RRF). Each document stores a 256-bucket float32 vector (1024 bytes) in `.autoharness/memory.db`; cosine search scans stored candidates. This is lexical similarity with possible hash collisions, not learned semantic embeddings or a LEANN index. There is no measured percentage storage-saving claim. Runtime dependencies are Python standard library only.
- **`harness_memory_reconcile(prune_orphans, kind)`**: reconciles persistent memory against ground-truth AST symbols and files, detecting orphaned and contradictory records.
- **`harness_codemap(path, query)`**: compact AST Symbol Map, symbol call graphs, impact analysis, dependency cycle detection, and Anti-Shim sentinel checks without LLM tokens.
- **`harness_slots(action, target)`**: inspects, exports, and diffs the 8 canonical harness slots (`system_prompt`, `guardrails`, `memory`, `skills`, `tool_guidance`, `scripts`, `subagents`, `middleware`).
- **`harness_simulate_action(action_type, target, command)`**: dry-run consequence simulation calculating reversibility tier, blast radius, risk score, and rollback guidance.
- **`harness_compress_output(file_path, command, kind, max_lines)`**: intelligent cascading output compression (`skim`), isolating failure anchors and tracebacks while pruning passing noise.
- **`harness_sentinel_verify(test_command, auto_rollback, pre_flight)`**, **`harness_sentinel_snapshot`**, and **`harness_sentinel_rollback`**: self-supervised regression sentinel and rollback guard restoring clean baseline snapshots on test or shim regression.
- **`harness_compact_session(transcript_path, keep_last, epoch_size)`** and **`harness_session_status`**: dynamic multi-tiered context window compaction (Tier 0/1/2) with full reversible logging.
- **`harness_swarm_status`**, **`harness_swarm_run`**, and **`harness_swarm_verify`**: multi-agent DAG task scheduling with declarative artifact barriers and strict role isolation.
- **`harness_drive_status` and `harness_drive_run`**: backlog iteration over `followups.json` with budgets. The default executor is unavailable; real execution requires an explicit `task_executor` through the Python API. A followup closes only after workspace changes and a supplied test command passes. Shared transaction snapshots preserve the dirty baseline for rollback.
- **`harness_permissions_status` and `harness_permissions_enable`**: consequence-aware permissions management.
- **`harness_tools` and `harness_call(server, tool, arguments)`**: direct schema inspection and classical
  single-tool execution.

It also publishes native `<server>__<tool>` tools with `tools/list_changed`. In Claude Code they appear
without a restart; in Codex and Gemini CLI the meta-tools are the reliable path. A server that arrived in
`gateway.json` through `git pull` does not start without approval on this machine
(`autoharness gateway approve`).

## Configuration Inventory & Code Intelligence

The following commands expose configuration inventory, experimental candidate scoring, and code analysis. Their execution limits are described below.

### 1. 8-Slot Modular Harness Scaffolding & Propose–Probe–Compose Loop
- **Canonical Slots**: Groups observed configuration into 8 read-only reporting slots (`system_prompt`, `guardrails`, `memory`, `skills`, `tool_guidance`, `scripts`, `subagents`, `middleware`).
  ```bash
  autoharness slot                      # inspect active slot configuration
  autoharness slot export               # dump structured JSON representation
  autoharness slot diff --target <file> # semantic diff between two harness states
  ```
- **Propose–Probe–Compose (`probe -k`)**: Generates candidate configuration deltas. Without a real caller-supplied `runner_fn`, execution reports `unavailable`, retains the baseline, and produces no scores, traces, or artifacts. The Python API can score traces from a supplied runner; this module supplies neither sandbox isolation nor runtime application of proposed deltas.
  ```bash
  autoharness probe -k 2                # reports unavailable without a real execution runner
  ```

### 2. AST Anti-Shim & Fake Implementation Sentinel
- **Zero-Token AST Inspection**: Automatically inspects modified code for deceptive agent shortcuts:
  - `EMPTY_STUB_BODY` (`pass`, `...`)
  - `TRIVIAL_RETURN_STUB` (`return True`, `return None` without logic)
  - `NOT_IMPLEMENTED_STUB` (`raise NotImplementedError`, `TODO`, `FIXME`)
  - `TRIVIAL_ASSERTION_CHEAT` (`assert True`, empty tests)
- **Automatic Evidence Guard**: `autoharness evidence diff` blocks recording evidence if stubs are detected.
  ```bash
  autoharness codemap <path> --check-shims
  autoharness codemap <path> --check-integrity   # Auto QA test hygiene (sleep, unreasoned skips, hardcoded env URLs/secrets)
  ```

### 3. Symbol Call Graph & Blast Radius Impact Analysis
- **Token-Free Code Intelligence**: Fast Python and Tree-sitter AST parser mapping caller/callee relationships, detecting dependency cycles, and tracing transitive blast radius of symbol modifications.
  ```bash
  autoharness codemap <path> --impact <symbol>   # impacted callers, callees, and test files
  autoharness codemap <path> --callers <symbol>  # direct call sites
  autoharness codemap <path> --arch              # cycle detection and architecture validation
  ```

### 4. Consequence-Aware Approval & Blast Radius Simulation
- **Pre-Execution Simulation**: Before human-in-the-loop approvals, AutoHarness simulates command effects, assigning a risk score (0-100) and reversibility tier (`READ_ONLY`, `REVERSIBLE`, `HIGH_RISK`, `IRREVERSIBLE`) alongside rollback guidance and affected file lists.
  ```bash
  autoharness simulate <target> [--action-type <type>]
  ```

### 5. Intelligent Cascading Output Compression (`skim`)
- **Token Budget Cascading**: Compresses verbose test suites, compiler outputs, and diff streams by 70–95%, isolating failing assertions, stack traces, and test counts while pruning passing noise. Preserves uncompressed logs in `.autoharness/logs/`.
  ```bash
  autoharness skim <file_or_command> [--kind auto|pytest|diff|traceback|compiler]
  ```

### 6. Regression Sentinel with Rollback Guard
- **Self-Supervised Code Refinement**: Automatically snapshots verified baseline working trees and rolls back destructive regressions or fake stubs if post-flight tests fail.
  ```bash
  autoharness sentinel run [--auto-rollback] [--test-command <cmd>]
  autoharness sentinel snapshot [--label <name>]
  autoharness sentinel rollback [--snapshot-id <id>]
  autoharness sentinel status
  ```

### 7. Dynamic Context Compactor & Layered Session Folding
- **Three-Tier Compression**: Prevents context exhaustion in long sessions by compressing history into Tier 0 (recent verbatim), Tier 1 (distilled with cascading skim), and Tier 2 (condensed epochs), achieving 70–85% token reduction with reversible logs in `.autoharness/folded/`.
  ```bash
  autoharness compact run [<transcript_path>] [--keep-last 5] [--epoch-size 10]
  autoharness compact status
  autoharness compact prune
  ```

### 8. Multi-Agent Contract-First Artifact Barriers
- **Swarm DAG Safety**: Enforces declarative artifact requirements (`expected_artifacts`, `barrier_assertions`, `allowed_paths`) and strict role isolation (`researcher`, `coder`, `verifier`, `critic`) across multi-agent workflows, blocking downstream hallucinations before they cascade.
  ```bash
  autoharness swarm verify [<plan_id>]
  ```

### 9. Dynamic Memory Drift Detection & Knowledge Reconciliation
- **Persistent Memory Auditing**: Reconciles `.autoharness/memory.db` against ground-truth workspace files and AST symbols. Identifies orphaned entries, stale references, and conflicting prescriptive rules (`--prune-orphans` cleans up broken records within an atomic database `SAVEPOINT`).
  ```bash
  autoharness memory reconcile [--prune-orphans] [--kind all|ruling|lesson|review]
  ```

### 10. Dynamic Secret Redaction & Credential Shield
- **Built-in Sanitization**: Automatically intercepts and redacts API keys (OpenAI, Anthropic, GitHub, AWS, Slack, JWT, database connection strings) in all execution outputs, logs, and evidence before LLM processing.

### 11. Domain-Agnostic Structural Stencil Scanner (`stencil scan`)
- **Geometric Landmark & Contour Framework**: Extracts edge geometry, contours, and anchor coordinates from raster/vector images or reference blueprints into domain-agnostic geometric stamps (`.autoharness/stencils/`) for high-fidelity alignment and ground-truth validation.
  ```bash
  autoharness stencil scan <image_or_file> [--threshold 0.0-1.0] [--max-points N]
  autoharness stencil list
  autoharness stencil show <id>
  ```

### 12. Modular Architecture & Decoupled Command Dispatch
- **Clean Separation of Concerns**: Core CLI dispatching decomposed into dedicated decoupled submodules:
  - `autoharness.cli`: Core execution loop, argument parsing, and task lifecycle management.
  - `autoharness.hooks`: Multi-agent session tracking, prompt interception, and pre-tool approval gating.
  - `autoharness.commands.subsystems`: Extensible subsystem handlers (gateway, memory, codemap, swarm, drive, permissions, sentinel, stencil, slot, probe, openspec).
  - `autoharness.commands.meta`: Audit, evaluation metrics, followups, journal, lessons, and rulings.

### 13. Swarm Concurrency Isolation & Intent Leases
- **Ephemeral Git Worktree Isolation**: Isolates concurrent subagents into dedicated detached HEAD Git worktrees (`git worktree add --detach <wt_dir> HEAD`), preventing file access conflicts with deterministic merge.
- **Intent Lease & Receipt-Gated Completion**: Path collision locks with TTL expiration (`IntentLeaseManager`) and cryptographically signed SHA-256 completion receipts (`SwarmReceipt`).
  ```bash
  autoharness swarm leases      # inspect active path locks and TTLs
  autoharness swarm receipts    # inspect verified completion receipts
  ```

### 14. In-Process AI Gateway Circuit Breaker
- **Cascading Failure Protection**: Circuit breaker for MCP tools with `CLOSED`, `OPEN`, and `HALF_OPEN` state transitions, automatic cooldown recovery, and fallbacks. In-process LRU cache with TTL expiration.
  ```bash
  autoharness gateway circuit   # inspect active tool circuit breaker health
  ```

### 15. Clawvet-Style Offline AST Security Gatekeeper
- **Deep Syntax Inspection**: Static Python AST scanner detecting code execution primitives (`eval`, `exec`, `subprocess(..., shell=True)`), credential targets (`.env`, `.ssh/id_rsa`, `.aws`), and obfuscation in skills and MCP server declarations.
  ```bash
  autoharness vet <candidate>
  ```

### 16. OpenSpec Spec-Driven Development Compatibility Bridge
- **Full Companion Coexistence**: Native compatibility with OpenSpec (`/opsx:*` slash commands and `openspec` CLI), allowing early artifact generation (`openspec/`, `proposal.md`, `specs/`, `design.md`, `tasks.md`) without hook blocking, with bidirectional task synchronization into AutoHarness followups.
  ```bash
  autoharness openspec status   # detect OpenSpec workspace and changes
  autoharness openspec sync     # sync tasks.md checklist items to followups
  autoharness openspec changes  # list active and archived changes
  ```

### 17. Multiagent Peer Challenge & Sentinel TDD Enforcement
- **Two-Sided Peer Review Challenge**: Arbitrates critic claims against author defenses and code evidence, synthesizing consensus resolutions (`overruled`, `compromise`, `upheld`).
- **Sentinel TDD Red/Green Discipline**: Enforces that bug-reproducing tests fail cleanly (RED phase) before implementation and verifies the transition to GREEN after code changes.

### 18. Execution Quality, Hindsight Replay & State-Bound Verification
- **Post-Verification Diff Minimization (DRA) & Worktree Hygiene**: `evidence.add_diff` flags residual debug/whitespace-only diffs (`analyze_diff_residue`), and `teardown` prunes stale git worktrees (`cleanup_stale_worktrees`).
- **Structural Shell/DB Consequence Analysis & Failure Capture**: `consequence.py` inspects shell pipelines and destructive SQL/DB patterns; failed `verify run` executions capture `failure_capture` tails for post-mortem analysis.
- **Hindsight Replay & Offline Run Pruning**: `lessons.extract_hindsight_lessons` surfaces `failed -> passed` recovery transitions at `teardown`, while `runs.summary` includes `pruned_runs` folding older runs.
- **Deterministic Step Enforcement & State-Bound Verification**: `cmd_brief` records `enforced_steps` (`sentinel.enforce_required_steps`), `evidence.add` attaches `inputs_digest` and `visual_check` (`verify_visual_artifact`) for `.svg`/`.png` deliverables, and `critic_prompt` includes `qa_handoff` packets.

### 19. Durable Checkpointing, Non-Git File Rewind, Blast-Radius & Lazy MCP Skills
- **Non-Git File Rewind (`autoharness rewind`)**: `transactions.py` provides `snapshot_files`, `list_snapshots`, and `rewind_snapshot` for atomic workspace snapshots and rollback without requiring Git.
- **SQLite Durable Checkpoints & 16×9 Stencil Grid**: `drive.py` adds `CheckpointStore` on stdlib `sqlite3` with state-machine transition validation (`VALID_CHECKPOINT_TRANSITIONS`) and convergence regression checks; `stencil.py` adds `grid_16x9` extraction and `compute_grid_convergence`.
- **AST Blast-Radius, ThreatDefence Signatures & Boundary Contracts**: `consequence.py` adds transitive Python import blast-radius analysis (`compute_ast_blast_radius`, including relative imports) and `AGENTIC_THREAT_SIGNATURES` command scanning; `swarm.py` adds `validate_boundary_contracts`.
- **Skill ROI Telemetry**: `telemetry.py` (`compute_skill_roi`) and `lessons.py` (`skill_roi_recommendations`) correlate installed skills with verification pass rates, critic findings, `outcomes.json`, and `insights.json`.
- **Lazy Skills over MCP & Elicitation**: `gateway.py` exposes `harness_skills_list`, `harness_skill_load` (compact metadata discovery and on-demand section loading), and `harness_elicit` (`elicitation/create` protocol round-trip with client capability tracking).

### 20. Verification Speed, Token Economy & Crash-Safe Recovery (v1.3.0)
- **Multi-Target Verification & Input-Bounded Memoization**: `verify run "<cmd>" --for B1,B2,E1` satisfies multiple brief items in one run and reuses identical passed runs on matching `tree_state` and `inputs_digest` (bypass with `--no-cache`).
- **Critic Payload Diet & Tiered Reviewer Routing**: `latest_by_slot` deduplicates `component`/`facts`/`stencil` evidence and pins stable prompt prefixes; `select_reviewer_tier` routes `vet` and round-1 `critic` to `fast_reviewer_model` and subsequent/arbiter rounds to `frontier_reviewer_model`.
- **Stagnation Detector, Early Pivot & Tabu Memory**: `compute_failure_signature` and `detect_run_stagnation` flag repeated identical failures; `zero_gain_early_pivot` triggers `needs_approach` on critic round `>= 2` without coverage gain and persists deduplicated `tabu_approaches`.
- **Incremental Briefs & Tier-0 AST Gates**: `brief --patch` updates existing briefs or recovers failed drafts; `verify_brief_code_consistency` blocks imports of `skip`-marked packages; `analyze_maintainability` and `check_component_composition` guard function size, nesting depth, and cross-component Python `ImportFrom` contracts.
- **Harness-Tax Scorecard & `autoharness salvage`**: `status` and `teardown` report `harness_tax` (wall-clock, CLI calls/errors, memoized runs, est. prompt tokens); `cmd_init` isolates `.autoharness/tasks/<id>/scratch/`, and `autoharness salvage [--force]` safely recovers interrupted tasks and extracts hindsight lessons.

### 21. Auto QA Gates, UI Anti-Slop & Docs Integrity (Unreleased)
- **UI Anti-Slop Audit (`detect_ui_slop`)**: `stencil.py` and `evidence.py` automatically scan `.html`/`.htm`/`.css`/`.tsx`/`.jsx`/`.vue`/`.svelte` artifacts (bounded to 512 KB) in both `evidence.add` and `evidence.critic_prompt`.
- **Browser E2E & Anti-Cheat Verify Gates**: `verify guide browser` enforces zero `console`/`pageerror`, zero HTTP `>= 500`, post-action DOM assertions, and resilient `get_by_role`/`get_by_test_id` locators; `runs.py` rejects bare `mock.called`/`call_count` (including comparisons like `assert m.called is True`), empty `assert_called()`, and `time.sleep()` inside verify checks.
- **Auto QA RepoIntegrity & Docs Integrity**: `autoharness codemap <path> --check-integrity` scans multi-language test files (Python, Java/Kotlin, JS/TS) for flaky sleeps, unreasoned skips, and hardcoded environment URLs/secrets; `autoharness ontology check --docs` validates relative `.md` links, zero-orphan `README.md` indexes, and YAML frontmatter.
- **2026 Trusted Registries**: Discovery and trust vetting include `nvidia/skills` and `docker/mcp-registry` alongside component coverage enforcement.

## Security in short

- Only what passed the trust check, or what the user said "yes" to, is installed.
- Skills are scanned before they are copied into the project. Secrets are never written into
  configs, only `${ENV_VAR}`.
- An independent subagent checks the user's constraints, not the agent that wants to install.
- Task records are signed (HMAC, the key lives outside the project). An edit that goes around
  autoharness shows at teardown, and the hook keeps tools away from the key.
- Only what autoharness installed on this machine is removed.
- The hook and `--approve` frame the procedure; they are not a sandbox. Where each protection ends
  is described in [docs/security.md](docs/security.md).

## Quick start

```bash
uv tool install git+https://github.com/D-Shey/autoharness   # the CLI (needs uv; skills and MCP need Node.js)
autoharness agents                                          # which agents are found
cd /path/to/your/project
autoharness --agent claude install-skill                    # the skill for the agent (--user --all: every agent)
autoharness --agent claude gateway install                  # optional: MCP servers without restarts
autoharness --agent agy gateway install --user              # the same for every project (agy, Cursor, Gemini, Qwen, GigaCode)
autoharness install-hook                                    # optional: Claude Code does not start without a brief
autoharness --agent agy install-hook                        # the same for Antigravity CLI
```

If `autoharness` is not found, run `uv tool update-shell` and open a new terminal. Restart the agent
and give it a task.

| Agent | `--agent` |
|---|---|
| Claude Code | `claude` |
| Codex CLI | `codex` |
| Gemini CLI | `gemini` |
| Qwen Code | `qwen` |
| GigaCode CLI | `gigacode` |
| [Strands harness](https://github.com/strands-agents/harness-sdk) | `strands` |
| Antigravity CLI | `agy` |
| Cursor | `cursor` |
| Kimi Code | `kimi` |
| OpenCode | `opencode` |
| ZCode | `zcode` |

## Documentation

- [docs/reference.md](docs/reference.md): every command and where everything is kept. It also covers
  follow-ups found outside the task (`followup`), measuring the benefit (`eval record|batch|compare`),
  settled disputes (`ruling`) and settings (`config`).
- [docs/installation.md](docs/installation.md): installing for every agent, the gateway, the hook,
  uninstalling.
- [docs/security.md](docs/security.md): how each protection works and where it ends.
- [docs/design/](docs/design/): the specs and plans features were built from.
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), [CHANGELOG.md](CHANGELOG.md).

## Limitations

- Quality still depends on the model. AutoHarness makes it prepare, check itself against the
  original and learn, but it does not draw or write code for it.
- autoharness's checks are formal. It sees that a search ran, a skill changed, facts were recorded,
  but not how good they are. The substance is judged by the critic, and the critic is a model too.
- A task's text can leave a choice open that only its author could settle. The brief and the critic
  pick what a person would most likely expect, which is not always what a hidden check wants.
- The gateway does not do OAuth sign-in or the legacy SSE transport: such servers go into the agent's
  config and need a restart.
- `allowed_hosts` limits remote servers only. A local process connects wherever it wants.

## Development

```bash
git clone https://github.com/D-Shey/autoharness.git && cd autoharness
uv tool install -e .            # the autoharness command sees edits right away
uv run --extra dev pytest       # tests; uv creates .venv and installs pytest itself
```
