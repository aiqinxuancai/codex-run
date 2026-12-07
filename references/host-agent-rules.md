# Universal Host-Agent Rules — Orchestrating Local Codex CLI as a Subagent

Copy or adapt this section into your host agent's global or project instructions
(`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.cursor/rules/`, etc.).

---

## 1. Role Division (Host Agent = Lead Director, Codex CLI = Subagent Executor & Auditor)
- **Host Agent owns directly**:
  - Architecture decomposition, design lock-in, interface contracts, and final technical decisions.
  - Browser automation, live web research, multimodal / UI visual acceptance, and user clarification.
  - Small 1–2 file edits, rapid bug fixes, and sensitive/security-critical parsing or auth changes.
  - Final code diff review, audit triage, `git commit`, branch merging, and worktree cleanup.
- **Delegate to local Codex CLI** (load the `codex-delegate` skill and run its `scripts/codex_run.py`):
  - Cohesive 5–25 minute multi-file implementation + test verification waves (`--mode dev`).
  - Parallel disjoint submodule implementation (`--mode dev` across isolated `git worktree` + `--target-dir`).
  - Deep read-only codebase exploration or diff review (`--mode research` / `--mode review`).
  - Adversarial P0/P1/P2 design or code audits (`--mode plan-review` / `--mode audit`), hunting for counterexamples, lifecycle/concurrency flaws, weakened tests, and silent regressions.

## 2. Execution & Sandbox Discipline
- Never wrap Codex in heavy MCP polling loops. Dispatch `codex_run.py` as an asynchronous/background shell task and wait for completion; read `result.md` (and `progress.log` only when debugging).
- Pass long, multi-line, or quote-heavy prompts via `--prompt-file` or `stdin`, never raw shell-quoted CLI arguments.
- Enforce strict least privilege: `dev` runs in `workspace-write`; `audit` / `plan-review` / `review` / `research` run in `read-only`.
- Parallel `dev` waves are allowed **only** when file write sets are strictly disjoint and shared interfaces are locked, each with its own temporary `git worktree`, explicit `Owned` / `Out of scope` boundaries, and isolated build cache (`--target-dir` / `--env`). Codex edits and runs tests; the Host Agent reviews diffs and executes `git commit` & merge.

## 3. Mandatory Audit Triage Closed Loop
- Never blindly accept all audit findings. Verify every finding against real source code and classify it explicitly as **`Accept`**, **`Downgrade`**, or **`Reject`** (citing exact `file:line`).
- Fix all confirmed **P0 / P1** findings before merge; fix low-churn high-value **P2** findings opportunistically.
- **Oscillation circuit-breaker**: if fixing A breaks B or repeated audits oscillate, stop immediately and ask the user to decide.

## 4. KV-Cache & Session Continuity Discipline
- Batch cohesive module work per wave; never fragment one task into many cold-start calls.
- All `codex_run.py` sessions persist by default (never pass `--ephemeral`). Always use `codex_run.py resume <thread_id>` for follow-ups, audit fixes, or timeout recovery to maximize KV-Cache reuse.
