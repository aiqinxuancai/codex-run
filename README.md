# codex-delegate (`codex-run`)

Universal, zero-dependency Agent Skill & Python 3.9+ CLI orchestrator that lets **any AI coding agent** (Claude Code, Gemini CLI, Antigravity, Cursor, Windsurf, Cline, OpenCode, or custom automation) control the local **OpenAI Codex CLI** as a disciplined, sandboxed, KV-cache-friendly subagent.

## Features
- **Agent-agnostic & Portable**: Follows the open Agent Skills specification (`SKILL.md` + `scripts/` + `schemas/` + `references/`). Zero hardcoded machine paths; auto-detects local `codex` binary and `~/.codex/config.toml` defaults (secrets always redacted).
- **Zero Third-Party Dependencies**: Pure Python 3.9+ standard library (`tomllib` on 3.11+ with built-in stdlib TOML fallback for 3.9/3.10; pure-stdlib RFC 6455 WebSocket client for optional `codex app-server`).
- **Strict Least-Privilege Sandbox**: Explicitly enforces `workspace-write` (`dev`) or `read-only` (`audit`, `plan-review`, `review`, `research`), overriding permissive local config defaults.
- **Persistent Sessions & KV-Cache Reuse**: Never passes `--ephemeral`. Emits `thread_id` and copy-pasteable `resume` command on startup; `resume` automatically inherits the tracked thread's mode & sandbox.
- **Dual Backend (`app-server` + `exec` fallback)**: Automatically reuses a running local capability-token-authenticated `codex app-server` daemon (enabling `fork` & live mid-turn `steer`), and smoothly falls back to `codex exec --json`.
- **Production Hardening**: Generous wall-clock timeouts (40–60 min) + idle watchdog (10–12 min), clean cross-platform process-tree teardown, Windows UTF-8 / `CREATE_NO_WINDOW` / `.cmd`+`.exe` support, safe `stdin` / `--prompt-file` delivery, streaming `progress.log`, clean `result.md`, and optional `--json-summary`.
- **Parallel Worktree Ready**: Built-in `--target-dir` (auto-sets `CARGO_TARGET_DIR` + `CODEX_TARGET_DIR` and adds writable root in `workspace-write`), `--add-dir`, and `--env KEY=VAL`.

## Directory Layout
```text
.
├── SKILL.md                          # Universal Agent Skill instructions (for any host agent)
├── README.md                         # Quickstart, installation & command cheatsheet
├── schemas/
│   └── audit-report.schema.json      # Strict P0/P1/P2 adversarial audit JSON Schema
├── scripts/
│   ├── codex_run.py                  # Cross-platform Python 3.9+ stdlib orchestrator
│   └── test_codex_run.py             # Unit test suite (stdlib unittest)
└── references/
    └── host-agent-rules.md           # Drop-in rules snippet for AGENTS.md / CLAUDE.md / GEMINI.md
```

## Install Into Any Host Agent

Copy or symlink this directory as `codex-delegate` into your agent's skill folder:

| Host Agent | Global Skill Path | Project-Local Skill Path | Rules File (optional) |
| :--- | :--- | :--- | :--- |
| **Antigravity / Open Standard** | `~/.agents/skills/codex-delegate/` (+ `~/.gemini/config/skills.json`) | `.agents/skills/codex-delegate/` | `~/.gemini/GEMINI.md` |
| **Claude Code** | `~/.claude/skills/codex-delegate/` | `.claude/skills/codex-delegate/` | `~/.claude/CLAUDE.md` |
| **Gemini CLI** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `~/.gemini/GEMINI.md` |
| **Cursor / Windsurf / Cline / OpenCode** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `AGENTS.md` / `.cursor/rules/` |

You can also point any agent directly at this repository directory without copying.

## Daily 5-Command Cheatsheet

Set `S` to `<path-to-repo>/scripts/codex_run.py`:

1. **Check resolved model, timeouts & backend status**
   ```bash
   python "$S" status
   ```
2. **Dispatch cohesive multi-file dev wave (`workspace-write` + isolated build cache)**
   ```bash
   python "$S" run --mode dev --cwd "/path/to/repo" --target-dir "/path/to/target" --prompt-file task.md
   ```
3. **Run adversarial P0/P1/P2 code or plan audit (`read-only` + structured JSON schema)**
   ```bash
   python "$S" run --mode audit --cwd "/path/to/repo" --prompt-file audit.md
   ```
4. **Run read-only codebase research or diff review (`read-only`)**
   ```bash
   python "$S" run --mode research --cwd "/path/to/repo" --prompt-file research.md
   ```
5. **Resume thread for follow-ups or timeout recovery (reuses KV-Cache & sandbox)**
   ```bash
   python "$S" resume <thread_id> --cwd "/path/to/repo" --prompt-file followup.md
   ```

> **Optional standing daemon & mid-turn steering**: Run `python "$S" daemon run` in a dedicated terminal/daemon task; subsequent `run` / `resume` / `fork` calls automatically reuse it and allow `python "$S" steer <thread_id> --prompt "..."`.

## Verify Locally
```bash
python scripts/test_codex_run.py
python scripts/codex_run.py status
```
