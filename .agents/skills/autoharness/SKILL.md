---
name: autoharness
description: Use at the start of any non-trivial task, even when many tools are already available, especially work that must match something real (a film scene, a design, a product, a brand, an API) and so needs references, current docs or data you have not looked at yet, or a way to check the result against them. Also use whenever you are blocked because a tool, input or know-how is missing (not because you need to think harder). Works out what a good result is and what is missing, finds and vets MCP servers and skills against the user's constraints, installs them for the task, and at the end keeps them in the project or removes them (configurable).
---

# AutoHarness

You start almost bare and build the harness this task needs: references, docs, tools and a way to
check the result. The `autoharness` CLI does the bookkeeping (lockfiles, trust checks, teardown); you
do the thinking. Every command prints JSON with a `next` field: **follow `next`**, it carries the
detailed procedure for the step you are in, so never cut a command's output short. Exit code `3`
means **stop and ask the user**. Long texts with quotes, brackets or `;` (a brief, a review, a
measurement) go in a JSON file instead of the command line: `--args-file <file.json>` with
`{"diff": "...", "worst": "minor"}`. Before the brief no file can be written, so pass the JSON on
stdin: `autoharness brief --args-file - <<'EOF'` ... `EOF` (Bash) or `@'` ... `'@ | autoharness
brief --args-file -` (PowerShell).

If the hook is installed, tools that do work stay blocked until `init` (light) or `init` and `brief`
(full). Reading files stays open. `.autoharness/` holds the task's records: only autoharness
commands write there (the records are sealed, and teardown refuses an edited one). If the hook
stops the end of your turn while your task is open, finish it, or say you are waiting on the
user and end the turn again. Skip the harness only when the user explicitly said so:
`autoharness waive <session id> --reason "<their words>"`, then tell them.

A task belongs to the agent session that started it. If another session's task is active, you are
told about it and stay blocked: tell the user; only if they want you to carry it on (or that
session is gone), `autoharness claim <your session id> --reason "<their words>"`.

## 1. Start at the right level

```bash
autoharness --agent <codex in Codex CLI, agy in Antigravity CLI, kimi in Kimi Code> init "<the user's task, verbatim>" --mode light|full|reviewed|auto
```

- `light`: a chore that needs no capability (a typo, a git commit). No search, no brief: do the
  work, verify it, `teardown`. A task that needs any capability of the catalog (an API, a browser,
  tests, debugging, an image to match) is not a chore: `init` raises it to full.
- `full` (default): something the result must match or a way to check it is missing. Search,
  brief, vet, install.
- `reviewed`: full, and an independent critic must pass the result before teardown.
- `auto`: full when the task text matches a catalog capability, else light. Keyword matching
  misses both ways, so prefer choosing yourself.

Raise a running task instead of starting over: `autoharness mode full` when a capability gap
appears, `autoharness mode reviewed` when the result turns out to need an independent check.
If `init` warns that an installed copy of this skill is out of date, tell the user the
`install-skill` command it names.

In full mode, answer in writing before listing tools:

1. **What does a good result look like, and how will I tell?** A quality bar and a check, not
   "it renders".
2. **What input is missing?** The original the result must match, not someone's version of it (the film still, the product
   photo, the API's actual response, sample data), not a description of it. Working from memory
   when the real thing can be looked up is a capability gap, often the biggest. Get it first.
3. **What are the user's constraints?** Verbatim ("no new dependencies", "must run offline").
4. **What interface does the task name but leave open?** A function, command, file format or API
   that something else will call or read, without its exact form (argument order, names, types,
   output layout). The words the task does use are clues (it says "domain": take a domain, not
   your own `lower`/`upper`). Look for a real example first (docs, the usual package, callers in
   the code); without one, accept the common forms of the call and write the assumption into
   `--inputs`, so the critic checks it.
5. **What does the person who asked expect where the task leaves a choice open?** A requirement is
   what they want, and they cannot always be asked. For each open choice (a format, a value or a
   formula, what a field holds) pick what they would take for granted on first look: the plain,
   simple form, where what they see is what is there, nothing they did not ask for, clean to look
   at. A tool's or skill's advice does not decide it for you. Record it with `--expects`.

Then list capabilities: *capability — why — how I will verify it works*. Pick the smallest set
that lets you **verify** the result, not only produce it. Missing input and know-how often need
no install at all (web search, a browser, a headless render you already have).

## 2. Discover (full)

**Check `brief_checklist.preparation` first.** For `local`, skip remote discovery, web research
and installation. Inspect the inputs and existing tools. Run `autoharness brief` with
`--goal --inputs --expects --constraints --method --verify` and any required project fields.
Use a short verbatim constraint and explain the local method. Omit domains, candidates and gaps
together. If a capability is missing, use the standard discovery and brief below.
Otherwise go directly to section 5. Follow the returned `review_policy` and project instructions.
When independent review is optional, run meaningful integrated checks and self-review before teardown.
For a required review start one round on a working result and wait for its verdict before retrying.

**Standard preparation**

`init` already searched: read every entry in `discovered`, and reuse a matching recipe
(`autoharness recipe show <name>`, score above ~0.3). `rejected_before` names candidates earlier
tasks skipped or removed, with why: pass over them unless the reason does not apply. Where that falls short:

```bash
autoharness need <capability> --reason "<why>"   # curated + your saved local skills
autoharness search mcp|skill "<query>"            # MCP registry, skills.sh
```

Prefer local skill → curated entry → high-trust result → nothing. Install only what beats the
tools you have: a CLI (`gh`, `psql`, `xerj`) needs no MCP server. A skill is know-how, not a tool: when you
have to see and operate something live (a page, an app), step by step, cover it with an MCP server
(`brief` asks for one); a script written blind does not show you what is on screen.

**Prepare like an engineer, not head-on.** Building an aircraft takes aerodynamics, materials,
strength, control theory; every non-trivial task likewise splits into areas of know-how. List them
(`--domains`), and for each ask: what do I actually know, what is known out there (skills, servers,
docs, worked examples, algorithms), how will I test the hypothesis? Search each area
(`autoharness search skill|mcp "<query>"`, `autoharness need`), take what fits, and where nothing
fits create the skill yourself from what you read (`--gaps "create ..."`), filled before the first
result. "I know how" is not a cover: what you know goes into that skill.

**Research the method before you build.** Someone has usually solved this kind of task before:
search the web, the field's docs, papers, repos and tutorials for how it is done well (the
algorithm, the workflow, the known pitfalls), read the best two or three sources, and write the
steps down. This is deep research, not a single query: it is the difference between doing the
work from memory and doing it the way it is done well. The steps go into `--method`; reusable
know-how goes into a skill (`--gaps "create ..."`).

## 3. Brief (full)

```bash
autoharness brief --goal "<quality bar>" --inputs "<missing inputs, how you get them>" \
  --expects "<open choice>: <pick> - <why they would expect it>; ...  (or none: <why>)" \
  --domains "<area>: skill|mcp|create <name> (searched: <query>); ..." \
  --method "<technique or steps>: <url>; ...; searched: <queries>" \
  --constraints "<verbatim>" --verify "<checks, against what>" \
  --candidates "<name>: take|skip, why; ...; searched: <queries>" \
  --gaps "create <skill-name>: <capability>; ..."   # or "none: <why tools at hand cover it>" \
  --components "<name>: <what it does / how to verify alone>; ..."   # decompose into 2-4 isolated subcomponents (or none)
  # --fidelity "<level to judge at>" --techniques "<technique: principle; ...>" (required for visual/media work)
  # optional: --review critic|pair (pair: + a code-quality reviewer)
  #           --preserve "<existing behaviour that must keep working>"
```

Number the goal's parts (`1 ...; 2 ...`): they become brief items B1, B2, ... (and C1, C2, ... for
`--components`, P1, ... for `--preserve`), which checks and the critic report on one by one.

Give a verdict for every plausible candidate. Show the user the brief in a few lines.
For browser, API (your own, or a third-party one: `api-client`), logs or database checks, `autoharness verify guide <kind>` has a template:
pass `--verify-template <kind>` instead of `--verify`. Visual work needs real image references
(.png, .jpg, etc., never text descriptions or notes), at least two results and a critic before teardown;
`brief` lists what this task owes.

**No fitting skill for real know-how? Create it** (`--gaps "create ..."`):
`autoharness skill new <name> --description "<when to use>"`, fill When to use / Steps / How to
verify from what you found (no absolute paths, secrets or people's names) before producing the
result, follow it, and update it as you learn. Values you measured in this project (a threshold, a
mapping, a colour) go under "Facts found here", apart from the procedure: the next task re-checks
them. Teardown refuses while a planned skill is missing or unfilled. Then check it helps:
`autoharness skill test <name> --task "<a realistic request>"` (1-3 tasks) has fresh subagents do
each task with and without it, `--judge` compares them blind, `--answer-file` records who won.

## 4. Vet and install

```bash
autoharness inspect mcp <name>
autoharness add mcp <name>  |  autoharness add skill <owner/repo@skill>
autoharness decision mcp|skill <name> select|skip --reason "..."
```

- Read what a candidate actually does (a skill's SKILL.md and scripts; `inspect` for a server)
  and check it against the constraints. A skill whose main content breaks one is no candidate;
  if you find out after installing, `autoharness remove` it and say so.
- `vet_required`: you do not judge the fit yourself. `autoharness vet mcp|skill <name>`, give
  its prompt unchanged to a fresh subagent, save the answer unedited to a file, record it with
  `--answer-file <file>`. No subagents at hand: `autoharness vet mcp|skill <name> --run
  cursor|agy|claude|codex|kimi` starts the reviewer and records its answer. On `breaks`, pick another.
- `approval_required` (exit 3): show the user name, trust score, reasons, needed secrets and any
  `egress` reason in one message; `--approve` only after a clear yes, never on your own.
- `rejected`: dangerous patterns found; pick another (`--force` only if the user insists after
  reading the findings).
- Never paste secrets into commands or files: tell the user which env var to set.
- A low-trust skill that brings little is worse than none: write down what you know instead.
- `already_installed`: an earlier task kept it; use it.
- `via: gateway`: works now, use Code Mode (`harness_search`, `harness_execute`) or `harness_tools` / `harness_call`. Otherwise the server is in
  `.codex/config.toml` (Codex CLI) or `.agents/mcp_config.json` (Antigravity CLI) or `.kimi-code/mcp.json` (Kimi Code): tell the user to do what their agent needs (Codex CLI: restart Codex; project .codex/config.toml is only loaded when the project is trusted; Antigravity CLI: restart agy so it picks up the new server; Kimi Code: restart Kimi Code (or run /mcp) so it picks up the new server), and continue what does not depend on it. If `add`
  suggests `autoharness gateway install`, offer it once (`--user` puts it in your own config, for
  every project): later servers then need no restart.

Smoke-test each new capability with one cheap call before relying on it; if it fails,
`remove` it and try the next. Do not debug a third-party tool for long.

## 5. Execute

When stuck, ask: *would more thinking fix this, or am I missing a capability?* Not seeing the
thing you must check, guessing at an API whose docs you have not read, or drawing something
you have not looked at are gaps: `autoharness need <capability> --reason "<what blocked me>"`
(after `mode full` in a light task), then resume.

A browser tool that refuses `file://` (Playwright MCP does) opens a local page or file over
`http://localhost` instead: serve the folder (`python -m http.server 8000`) in the background.

Matching a reference (an API's response, a sample file, a layout, a picture, the old behaviour)?
Take its facts from the reference itself with a tool, not from memory: field names and values,
sizes, positions, timings, the exact output. For codebases, avoid burning tokens reading whole files or searching blind with grep: extract exact definitions, signatures, and file:line coordinates with AST tools (`xerj def <symbol>`, `xerj search -k 3` or codebase MCP servers). Save them to a file and record it before the first
result (`autoharness evidence add <file> --kind facts`); the critic checks the result against them.

**Decompose, don't monolith.** Never try to solve or generate an entire complex scene, architecture or multi-component system in a single unverified pass. Break it into isolated subcomponents (for a picture: focal subject, secondary figure, perspective environment, atmosphere/lighting layers; for a system: data layer, protocol, state engine). Build and verify each subcomponent progressively before full assembly.

**Start small and build progressively.**
1. Select the smallest, most definitive isolated subcomponent.
2. Build it in isolation (e.g. `officer_k.svg`, `auth_token.py`).
3. Visually inspect or test it alone. Record it with `autoharness evidence add <file> --kind component --for C1`.
4. If a component looks flawed or tests fail, change the paradigm immediately: do not micro-tweak broken abstractions or geometry in-place. Pivot to a different representation, isolate the failure, and rebuild.
5. Assemble the first working result as soon as the isolated checks pass. Polish after integration. **Programmatic assembly, no manual copy-paste duplication.** Assemble verified components into the integrated system using modular imports, composition functions, or dedicated build pipelines (`import`, `<use xlink:href="...">`, modular templates). Avoid retyping or copy-pasting monolithic string blobs where regressions and stale geometry hide.
6. Only once all individual components are verified and assembled, verify the integrated base (`autoharness verify run "<command>" --for B1`) and record (`autoharness evidence add <file> --kind result`).

**Resist LLM defaults and training biases.** Models naturally gravitate towards symmetric 2D flat templates, generic stubs and standard boilerplate. When matching a real reference, discard default memory shortcuts: construct geometry, anatomy and architecture directly from authentic domain principles (e.g. 3/4 perspective planes, foreshortening, anatomical landmarks, structural framing).

**Syntactic checks vs Semantic expertise.** Programmatic tests (`verify run`) check formal invariants (types, schema, exit code, pixel bounds, syntax). The independent critic (`autoharness critic`) evaluates deep semantic fidelity, architecture, and aesthetic nuance against facts and references. A passing exit 0 test is not enough on its own: follow the review policy for this task.

**Visual feedback loop.** In visual or layout tasks, never write hundreds of coordinate numbers blindly. Render the component to an image and inspect it with your eyes at each milestone before proceeding to the next layer.

**Change paradigm on friction.** If two rounds of review flag the same part or structural defect, stop micro-tweaking the same code in place. Change the underlying representation or method: isolate the failing component, test it alone, and rebuild its structure from measured reference facts.

Found work outside this task (a bug next door, a critic point beyond the brief)? Do not fix it
now and do not drop it: `autoharness followup add "<what, where>"`. `init` shows open follow-ups;
close one a task settles with `autoharness followup done <id> --note "..."`.

## 6. Finish

Use the independent review commands below when required by the task, user or project, or when significant uncertainty remains.

1. **Verify against the quality bar and keep the evidence** (light mode: verify, then teardown).

   ```bash
   autoharness evidence add <file> --kind reference|facts|component|result   # reference, facts, subcomponent, or whole result
   autoharness evidence add <file> --kind result --closeup   # a close-up or part of the latest whole result
   autoharness verify run "<test command>" --for B1|C1|preserve   # autoharness runs it: exit code decides
   autoharness evidence diff                                 # code: the whole working-tree diff
   autoharness review --by self --diff "1 <most important>; 2 ..." --worst blocker|major|minor|none
   autoharness critic                                        # prompt for an independent reviewer
   autoharness review --by critic --answer-file <file>
   autoharness critic --run cursor|agy|claude|codex|kimi                 # or: autoharness starts a read-only critic itself
   ```

   A check must be able to fail when its item is not met. AutoHarness runs an AST Anti-Hollow Test
   Sentinel: checks that only verify superficial conditions (such as `os.path.exists`, `root.tag == 'svg'`,
   `len(...) > 0`, substring matching in file content, or lack of assertions) are marked as `hollow_check: true`.
   Hollow checks do not count towards satisfying brief items, and block `review --by self --worst none`.
   Artifacts are similarly inspected for structural complexity: an SVG with <20 elements, <4 paths, or
   missing gradients/composition, or stub code, is flagged as hollow and blocks `teardown`.
   A check that is a command goes through `verify run`, never "I ran it and it passed": the run is
   tied to the code it saw and goes stale when the code changes, so run it again after your last
   edit. With `--preserve` in the brief, teardown needs a passing `--for preserve` run. A command
   that cannot fail (`true`, `echo ok`, `python -c "pass"`) is not a check and does not count.
   When a check fails, fix the code, not the check. If the check itself was wrong, teardown shows
   that it changed after it failed, so tell the user why. Command arguments and trailing flags (e.g. `--for B1`)
   are safely handled on all platforms. No subagents at hand (or the critic must
   be another model)? `critic --run <agent>` starts the reviewer itself.

   After a critic finds blocking problems, do not fix from memory what your skills do not teach:
   research how that part is done well and write it into the skill with the address of the page you
   took it from; with a reference, measure the parts the critic names from it and add that as facts
   (`--kind facts`). Then build them through those measurements, not by eye. The next result is
   refused until a skill cites a new page and the new facts are in. The critic's words restated as
   rules are not research.

   Work in rounds: block in the base, add the result, run the critic, then compare each result side by side with the reference, fix the most important
   differences, repeat. `--worst` is the worst still-fixable difference: blocker (fails its
   purpose), major (clearly wrong at a glance), minor (polish, or beyond the brief's fidelity).
   **You are not the judge of your own work**: give the `critic` prompt
   unchanged to a fresh subagent, save its answer unedited and pass the file; never write that
   file yourself. The task may stop when the latest critic verdict is `minor` or `none`.
   Disagreeing is not dropping: `autoharness critic --dispute "<point>"` lets a fresh critic
   rule; record its ruling with the review, `--settled "<point and ruling>"`. If the user
   rejects a critic's point, record it: `autoharness ruling add "<point>" --reason "<their
   words>"`. Settled points and rulings reach every later critic in the project. With
   `brief --review pair`, `critic` gives two prompts: the critic, and a code-quality reviewer
   under `quality`. Give them to two fresh subagents in parallel, or use `critic --run`. Record
   both in one round: `review --answer-file <critic's> --quality-file <quality reviewer's>`. When `review` answers `change_approach`, `arbitrate` or `limited`, its `next` says
   exactly what to do. In visual work each critic also compares the result blind with the best
   earlier one; "Went backwards" in `next` means the earlier one is closer: restore what got worse
   before fixing more. `ask_user` (exit 3, after many rounds that still block): stop, show the user
   its `trend` and ask whether to go on or accept. Code edited after a review needs a new `evidence diff` and review.
   Run an arbiter's check with `check --run "<script>"`; where you had to check differently from
   its words, say so with `--deviation "<what and why>"` rather than adjusting it quietly.
   If the user accepts the result as it is or tells you to stop: `autoharness teardown --accepted
   "<their words>"` (it does not hold the end up for lessons; offer them once instead). Only their
   words, never your own judgment: with the hook installed, `--accepted` and `--force` are refused
   until the user has written something since the task started.
2. **Save what you learned**: update each skill you created, then `autoharness skill save <name>`
   (exit 3: show name, description, warnings; `--approve` after a yes). Reusable know-how no
   skill covers goes into a new one the same way. When the task had friction (a check that failed
   before it passed, a loop, an arbiter, rounds that went backwards, the user stepping in),
   teardown stops once with status `lessons` and lists them: write what failed and what fixed it
   into a skill, save it, then tear down again (or again without, telling the user why). A
   conclusion too small for a skill is an insight: `autoharness lesson add "<when X, do Y,
   because Z>"`. The same conclusion from another task is merged into it, and its `confirmed`
   count grows. `init` shows the `insights` that bear on a task. Once teardown lists
   `ripe_insights`, fold each into a skill and run `lesson fold <id> --skill <name>`. A
   `local` skill or recipe in `init` may carry a `record` of earlier tasks; heed its `note`.
3. **End**: `autoharness teardown`, or `--save-recipe <name> --notes "<what it was good for>"`
   (`--query "skill|mcp:<query>"` to re-run a search next time) when the setup was useful. Pass `--keep`/`--remove` only when the user asked.
   If the project keeps a journal (`JOURNAL.md`, or the `journal` setting), teardown waits for this
   task's entry: `autoharness journal` shows a draft from the task's record in the journal's own
   form; add what was measured, where things live and what is left, put it where it says, tear down again.
4. **Tell the user** what was installed, kept and removed, any part ruled out of reach, any
   teardown warning (skipped discovery or brief), follow-ups left for later, and what is left for
   them (env vars, restart). Report what was checked as teardown's `checked` says, without
   upgrading it: runs (current or stale), where each critic verdict came from, checks you only
   reported, and brief items nothing checked.

`autoharness status` shows the harness and log (`--full` for everything), `audit` the decisions,
`remove`/`prune` take kept items off, `eval record|compare` measures runs with and without the
harness.

## 7. Advanced Scaffolding & Code Intelligence (Zero Token Overhead)

- **8-Slot Modular Harness Scaffolding (Google Research Harness² Model)**:
  `autoharness slot` — inspect the 8 canonical slots (system_prompt, guardrails, memory, skills, tool_guidance, scripts, subagents, middleware).
  `autoharness slot export` — export a read-only inventory of observed configuration; importing it does not apply runtime changes.
  `autoharness slot diff --target <file.json>` — compare two configuration inventories structurally.

- **Propose–Probe–Compose Contrastive Loop (Without Ground Truth)**:
  `autoharness probe -k 2` — generate candidate proposals. Without a real runner this reports unavailable and retains the baseline without scores or fabricated traces. The Python API accepts runner_fn; this module provides no isolation or automatic runtime configuration changes.

- **AST Symbol Call Graph & Blast Radius Impact Analysis**:
  `autoharness codemap <path> --impact <symbol>` — analyze direct callers, callees, transitive blast radius, and impacted test suites without consuming LLM tokens.
  `autoharness codemap <path> --callers <symbol>` — locate all direct callers across the repository.
  `autoharness codemap <path> --arch` — detect module dependency cycles and architectural boundary violations.

- **Anti-Shim & Fake Implementation AST Sentinel**:
  `autoharness codemap <path> --check-shims` — detect fake agent shortcuts, stubs, and mock cheats (`EMPTY_STUB_BODY`, `TRIVIAL_RETURN_STUB`, `NOT_IMPLEMENTED_STUB`, `TRIVIAL_ASSERTION_CHEAT`) without LLM tokens. Integrated automatically into `autoharness evidence diff` to guard evidence against hollow agent completions.

- **Consequence-Aware Approval & Blast Radius Simulation (Hugging Face arXiv:2610.40753)**:
  `autoharness simulate <target> [--action-type <type>]` / `autoharness permissions simulate` — simulate action blast radius, reversibility tier (`IRREVERSIBLE`, `HIGH_RISK`, `REVERSIBLE`, `READ_ONLY`), risk score (0-100), and rollback guidance before human-in-the-loop approvals. Exposed to agents via `harness_simulate_action` Gateway MCP tool.

- **Intelligent Cascading Output Compression (dean0x/skim Model)**:
  `autoharness skim <file_or_command> [--kind auto|pytest|diff|traceback|compiler|generic] [--max-lines 60] [--json]` — collapse passing test progress, verbose context, and noisy compiler logs by 70-95% while isolating failure anchors and root-cause exception lines with head+tail preservation. Persists full uncompressed logs to `.autoharness/logs/` for drill-down debugging. Exposed to agents via `harness_compress_output` Gateway MCP tool.

- **Self-Supervised Code Refinement & Regression Sentinel with Rollback Guard (Google Research Harness² Model)**:
  `autoharness sentinel run [--test-command <cmd>] [--auto-rollback] [--pre-flight] [--no-shims] [--json]` — execute pre/post-flight test verification alongside AST Anti-Shim checks; automatically rolls back destructive regressions or fake stubs to verified baseline snapshots.
  `autoharness sentinel snapshot [--label <name>]` — capture an atomic working tree fingerprint and lightweight file backup.
  `autoharness sentinel rollback [--snapshot-id <id>]` — safely restore repository to a verified snapshot with fail-safe protection against uninitialized state and automatic untracked artifact cleanup.
  `autoharness sentinel status` — inspect the active baseline snapshot and last verification result.
  Exposed to agents via `harness_sentinel_verify`, `harness_sentinel_snapshot`, and `harness_sentinel_rollback` Gateway MCP tools.

- **Dynamic Context Compactor & Layered Session Folding (Google Research Harness² & ACP Model)**:
  `autoharness compact run [<transcript_path>] [--keep-last 5] [--epoch-size 10] [--json]` — multi-tiered context window compression (Tier 0 Recent verbatim, Tier 1 Distill filtered with cascading skim, Tier 2 Epoch condensation) saving 70-85% token volume while keeping full reversible logs in `.autoharness/folded/`.
  `autoharness compact status [--json]` — inspect session compaction statistics, token reduction metrics, and active registry.
  `autoharness compact prune [--keep-last 5] [--json]` — rotate and purge older folded transcripts to reclaim disk space with atomic state registry synchronization.
  Exposed to agents via `harness_compact_session` and `harness_session_status` Gateway MCP tools.

- **Multi-Agent Contract-First Artifact Barriers & Role Isolation for Swarms (Google Research Harness² Model)**:
  `autoharness swarm verify [<plan_id>] [--json]` — audit DAG topology and validate declarative task artifact barriers (`expected_artifacts`, `barrier_assertions`, `allowed_paths`) and role boundaries (`researcher`, `coder`, `verifier`, `critic`). Blocks downstream branches immediately when an upstream barrier fails to prevent cascading agent hallucination.
  Exposed to agents via `harness_swarm_verify` Gateway MCP tool.

- **Dynamic Memory Drift Detection & Knowledge Reconciliation (Google Research Harness² Model)**:
  `autoharness memory reconcile [--prune-orphans] [--kind all|ruling|lesson|review|followup] [--json]` — audit SQLite persistent memory (`.autoharness/memory.db`) against ground-truth workspace files and AST symbols. Identifies orphaned records (deleted task directories or missing code files), stale references, and conflicting prescriptive policies with multi-token domain matching. When `--prune-orphans` is specified, permanently purges broken entries within an atomic database `SAVEPOINT` transaction while protecting historical review artifacts.
  Exposed to agents via `harness_memory_reconcile` Gateway MCP tool.

- **Domain-Agnostic Structural Stencil Scanner & Geometric Landmark Framework**:
  `autoharness stencil scan <image_or_file> [--threshold 0.0-1.0] [--max-points N]` — extract edge geometry, contours, and anchor coordinates from raster/vector images or reference blueprints into domain-agnostic geometric stamps (`.autoharness/stencils/`) for high-fidelity alignment and ground-truth validation. Also extracts JSON schemas, Python AST stubs, and document outlines. Automatically triggered when any reference is added via `autoharness evidence add <file> --kind reference`.
  `autoharness stencil list` — list all scanned structural stencils in `.autoharness/stencils/`.
  `autoharness stencil show <id>` — view detailed stencil blueprint, geometric landmarks, and contours.
  `autoharness stencil check <stencil_or_id> <target>` — check structural conformance of a target against reference stencil invariants.

