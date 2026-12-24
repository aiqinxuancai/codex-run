---
name: codex-delegate
description: >-
  Universal subagent orchestrator allowing any lead/host AI coding agent
  (Claude Code, Gemini CLI, Antigravity, Cursor, Windsurf, Cline, OpenCode,
  or custom agents) to delegate cohesive multi-file implementation waves,
  disjoint parallel worktree tasks, deep read-only codebase research, and
  adversarial P0/P1/P2 plan or code audits to the local OpenAI Codex CLI via
  the zero-dependency `scripts/codex_run.py` wrapper. Activate whenever a
  task benefits from 5-25 minute multi-file execution, independent submodule
  parallelism, cross-model adversarial auditing, or resuming a persisted
  Codex thread.
---

# Codex Subagent Delegation (`codex-delegate`)

Let **any host/lead coding agent** orchestrate the local OpenAI Codex CLI as a
disciplined, sandboxed, KV-cache-friendly subagent through
[scripts/codex_run.py](./scripts/codex_run.py) — zero third-party dependencies
(Python 3.9+ stdlib only), zero heavy MCP polling loops, strict least-privilege
sandboxing, persistent resumable threads, and clean artifact output.

> **Path portability**: Resolve `<SKILL_DIR>` to the directory containing this
> `SKILL.md` file. Always invoke `<SKILL_DIR>/scripts/codex_run.py` directly;
> `codex_run.py` locates `schemas/audit-report.schema.json` relative to itself
> and detects the local `codex` binary and `~/.codex/config.toml` automatically.

## 1. Role Division & Routing Policy

| Responsibility | Owner | Rationale |
| :--- | :--- | :--- |
| Architecture design, decomposition, interface locking, user alignment | **Host Agent (Lead)** | Holds conversation context & product intent |
| Browser automation, live web research, multimodal / UI visual checks | **Host Agent (Lead)** | Uses host's native interactive/visual tools |
| Small 1–2 file edits, rapid bug fixes, sensitive auth/parser changes | **Host Agent (Lead)** | Zero delegation overhead, tight direct control |
| Cohesive 5–25 min multi-file feature implementation + test verification (`dev`) | **Codex Subagent** | High-throughput autonomous edit-and-test waves |
| Disjoint parallel submodule implementation across isolated worktrees (`dev` x 2–3) | **Codex Subagent** | Parallel wall-clock speedup with zero merge conflicts |
| Deep read-only codebase exploration or diff review (`research` / `review`) | **Codex Subagent** | Large file-reading passes without bloating host context |
| Adversarial P0/P1/P2 code or design-plan audit (`audit` / `plan-review`) | **Codex Subagent** | Independent devil's-advocate counterexamples & regression hunting |
| Audit triage (`Accept`/`Downgrade`/`Reject`), diff review, `git commit` & merge | **Host Agent (Lead)** | Final quality gate & repository ownership |

### When NOT to Delegate
- Trivial 1–2 file edits you can finish directly in under 2 minutes.
- Pure web browsing, live UI visual acceptance, or user-clarification interviews.
- Fragmented micro-prompts (splitting one module into 10 cold-start calls wastes time and destroys KV-Cache).

## 2. Modes, Sandboxes & Timeouts

`codex_run.py` **explicitly enforces** least-privilege sandbox flags (`-s` and
`-c sandbox_mode=...`), overriding any permissive default (such as
`danger-full-access`) in `~/.codex/config.toml`. It **never** passes
`--ephemeral`, so every session persists for follow-ups and timeout recovery.

| Mode | Sandbox | Wall-Clock Timeout | Idle Watchdog | Default Schema | Best For |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `dev` | `workspace-write` | 60 min (3600s) | 12 min (720s) | None | Multi-file implementation & tests |
| `audit` | `read-only` | 50 min (3000s) | 11 min (660s) | [audit-report.schema.json](./schemas/audit-report.schema.json) | Adversarial P0/P1/P2 code audit |
| `plan-review` | `read-only` | 50 min (3000s) | 11 min (660s) | [audit-report.schema.json](./schemas/audit-report.schema.json) | Adversarial P0/P1/P2 design/plan review |
| `review` | `read-only` | 40 min (2400s) | 10 min (600s) | None | Diff / code review (Markdown) |
| `research` | `read-only` | 40 min (2400s) | 10 min (600s) | None | Deep read-only codebase research |
| `resume` / `fork` | Inherited from tracked thread (fallback `read-only`) | 50 min (3000s) | 11 min (660s) | Optional (`--output-schema`) | Follow-ups, audit fixes, timeout recovery, branching |

## 3. Universal Dispatch & Anti-Pitfall Rules

1. **Zero-polling async execution**:
   - Launch `codex_run.py` using your host agent's native background shell / async task mechanism and wait for completion notification (never wrap Codex in busy-wait sleep/MCP polling loops).
   - If the host agent uses a network-isolated local shell sandbox, allow local CLI + outbound API execution for `codex_run.py` calls that invoke `codex`.
2. **Safe prompt delivery (`--prompt-file` or `stdin`)**:
   - Always pass multi-line, non-ASCII, or quote-heavy prompts via `--prompt-file <utf8-file>` or piped `stdin` (or `--prompt-file -`). Avoid passing long prompts as shell-quoted `--prompt` arguments.
3. **Structured, context-friendly artifacts**:
   - Before execution begins, `codex_run.py` prints `artifact_dir`, `progress_log`, and `result_md`.
   - On the very first event, it immediately prints `thread_id` and an exact copy-pasteable `resume` command.
   - Terminal stdout stays compact (capped preview); read `result.md` for full output, and read `progress.log` only when debugging.
   - Add `--json-summary` when a host agent or automation pipeline wants a single machine-readable JSON summary on stdout.

### Host Agent Quick Notes
| Host Agent | Recommended Invocation Pattern |
| :--- | :--- |
| **Antigravity (`agy` / IDE / App)** | Run via `run_command` in background (`WaitMsBeforeAsync: 1000`, `BypassSandbox: true` on Windows where `codex.exe` needs AppData/network); wait for reactive task wakeup. |
| **Claude Code** | Run via Bash tool with `run_in_background: true` (or foreground for short reviews); pass prompts via temp `--prompt-file`; read `result.md`. |
| **Gemini CLI** | Run via shell tool with `--prompt-file`; inspect compact stdout and `result.md`. |
| **Cursor / Windsurf / Cline / OpenCode** | Run via integrated terminal tool with `--prompt-file` and `--json-summary` (optional); never paste long prompts inline into PowerShell. |
| **Custom Agents / CI Scripts** | Pipe prompt on `stdin` with `--json-summary` and parse `thread_id`, `status`, `result_md`, and `tokens` directly from stdout JSON. |

## 4. Command Templates

Let `<SCRIPT>` be `<SKILL_DIR>/scripts/codex_run.py`.

### A. Inspect Resolved Model, Per-Model Efforts, Context Limits, Timeouts & Backend
```bash
python "<SCRIPT>" status
python "<SCRIPT>" models
```
(`models` lists each locally available model together with its default/supported reasoning effort levels — e.g. `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`, or any model-advertised level — plus cached default/maximum context window sizes `ctx=<default>/max=<max>` when available, so the host agent can confirm model capabilities before passing optional overrides.)

#### Optional Context Window & Auto-Compact Overrides
Both `--context-window` (maps to Codex `model_context_window`) and `--auto-compact-limit` (maps to Codex `model_auto_compact_token_limit`) are **optional** on `run`, `resume`, and `fork` (when omitted, Codex uses `~/.codex/config.toml` or model defaults).

> **Confirm the target model's maximum context window before setting these flags.** Run `python "<SCRIPT>" models` (or check your model/provider documentation) first so `--context-window` does not exceed the model's supported cap, and always keep `--auto-compact-limit` strictly below the effective context window (typically leaving ~10% headroom for tool outputs and compaction):
>
> ```bash
> python "<SCRIPT>" run \
>   --mode dev \
>   --cwd "/path/to/repo" \
>   --model "gpt-5.6-sol" \
>   --context-window 1000000 \
>   --auto-compact-limit 900000 \
>   --prompt-file "/tmp/task.prompt.md"
> ```

### B. Cohesive Multi-File Implementation Wave (`dev`)
Write a UTF-8 prompt file containing **Goal**, **Owned files**, **Out of scope**, **Locked interfaces**, and **Verification commands**, then dispatch:
```bash
python "<SCRIPT>" run \
  --mode dev \
  --cwd "/path/to/repo" \
  --prompt-file "/tmp/task.prompt.md"
```

### C. Adversarial P0/P1/P2 Code Audit or Plan Review (`audit` / `plan-review`)
Automatically enforces `read-only` sandbox and mounts `schemas/audit-report.schema.json`:
```bash
python "<SCRIPT>" run \
  --mode audit \
  --cwd "/path/to/repo" \
  --prompt-file "/tmp/audit.prompt.md"
```
Your audit prompt should explicitly instruct Codex to act adversarially and hunt for:
- Concrete counterexamples and violated invariants
- Lifecycle, resource cleanup, and concurrency/race bugs
- Weakened tests, mocked-away assertions, and silent regressions
- Exact `file:line`, `trigger`, `impact`, and `minimal_fix` for every finding

### D. Read-Only Codebase Exploration or Diff Review (`research` / `review`)
```bash
python "<SCRIPT>" run \
  --mode research \
  --cwd "/path/to/repo" \
  --prompt-file "/tmp/research.prompt.md"
```

### E. Resume Existing Thread (KV-Cache Reuse & Timeout Recovery)
Follow-up edits, audit remediation, and timeout recovery MUST reuse the same `thread_id`:
```bash
python "<SCRIPT>" resume <thread_id> \
  --cwd "/path/to/repo" \
  --prompt-file "/tmp/followup.prompt.md"
```
(`resume` automatically inherits the tracked thread's `mode` and `sandbox`, falling back strictly to `read-only` if untracked; override explicitly with `--mode` or `--sandbox` if needed.)

### F. Branch Exploration (`fork`) & Optional Standing `app-server` Daemon (`daemon` / `steer`)
- `--backend auto` (default) reuses a running managed `codex app-server` daemon (loopback WebSocket secured with a random capability token) when no custom subprocess `--env`/`--target-dir` is given; otherwise it smoothly falls back to `codex exec --json`.
- Branch from an existing thread while preserving prefix cache:
  ```bash
  python "<SCRIPT>" fork <thread_id> \
    --cwd "/path/to/repo" \
    --prompt-file "/tmp/alt-approach.prompt.md"
  ```
- Optional standing daemon for zero cold-start & mid-turn steering:
  ```bash
  # Foreground (for supervisor / daemon tasks) or `daemon start` (detached)
  python "<SCRIPT>" daemon run
  # Inject guidance into an active turn mid-flight
  python "<SCRIPT>" steer <thread_id> --prompt "Focus strictly on error handling in parser.py"
  ```

## 5. Parallel `dev` Iron Rules (Git Worktree Isolation)

Fan out 2–3 concurrent `dev` subagents **ONLY WHEN**:
1. Module file write sets are **100% disjoint** (zero overlapping edited files).
2. All shared types, APIs, schemas, and interface contracts are **locked first**.

Mandatory isolation checklist:
- **Isolated temporary `git worktree` per subagent**:
  ```bash
  git worktree add ../wt-mod-a -b subagent/mod-a
  git worktree add ../wt-mod-b -b subagent/mod-b
  ```
- **Explicit scope boundaries in each prompt**:
  - `Owned`: exact paths the subagent may modify.
  - `Out of scope`: paths it must never edit.
- **Isolated build cache directory** (prevents Cargo / build lock contention across parallel waves):
  ```bash
  python "<SCRIPT>" run \
    --mode dev \
    --cwd "../wt-mod-a" \
    --target-dir "../wt-target-a" \
    --prompt-file "/tmp/mod-a.prompt.md"
  ```
  (`--target-dir` sets `CARGO_TARGET_DIR` + `CODEX_TARGET_DIR` and adds it to writable directories in `workspace-write`. Use repeatable `--env KEY=VAL` for other caches such as `GOCACHE`, `UV_CACHE_DIR`, or `npm_config_cache`.)
- **Commit & merge ownership**:
  - Inside `workspace-write`, Codex usually cannot write `index.lock` to the main repository's `.git/worktrees/` metadata directory.
  - **Rule**: Codex edits files and runs tests in its worktree; the **Host Agent** reviews `git diff`, runs final checks, performs `git commit`, merges branches, and removes temporary worktrees (`git worktree remove`).

## 6. Mandatory Audit Triage Closed Loop

**NEVER** blindly apply every audit finding. After any `audit` or `plan-review`, the Host Agent MUST inspect the referenced real source code and triage every finding explicitly:

1. **`Accept`**: Verified defect in real code.
   - Fix all confirmed **P0 / P1** items before merge (via `resume <dev_thread_id>` or directly if tiny).
   - Fix low-churn, high-value **P2** items opportunistically; otherwise document and defer.
2. **`Downgrade`**: Real issue, but lower severity or narrower trigger than claimed; explain revised severity.
3. **`Reject`**: False positive or already guarded elsewhere; cite exact contradicting `file:line`.
4. **Oscillation Circuit-Breaker**: If fixing A breaks B or repeated audit rounds oscillate, **stop immediately**, present the trade-off concisely, and ask the user to decide.

## 7. KV-Cache Discipline & Timeout Recovery

- **Batch cohesively**: Delegate one complete module/feature wave (5–25 min) per thread rather than many tiny cold starts.
- **Always `resume`**: Follow-ups on the same task must call `resume <thread_id>` to retain 80–95%+ KV-Cache reuse.
- **Zero-rework timeout recovery**: Exit code `124` (wall-clock timeout) or `125` (idle watchdog) kills the entire subprocess tree cleanly and prints the exact `resume <thread_id>` command — continue from that thread instead of restarting cold.

See [references/host-agent-rules.md](./references/host-agent-rules.md) for a copy-pasteable global rules block compatible with `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, and `.cursor/rules/`.
