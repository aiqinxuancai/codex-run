<div align="center">

# codex-run

**Let any AI coding agent orchestrate your local OpenAI Codex CLI as a subagent.**

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-2ea44f?style=flat-square)](#)
[![Cross-Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-555?style=flat-square)](#)
[![Agent Skills](https://img.shields.io/badge/standard-Agent%20Skills-7c3aed?style=flat-square)](./SKILL.md)

**English** · [简体中文](./README.zh-CN.md)

</div>

---

`codex-run` packages a portable [Agent Skill](./SKILL.md) and a lightweight Python CLI wrapper ([`scripts/codex_run.py`](./scripts/codex_run.py)) so **Claude Code, Gemini CLI, Antigravity, Cursor, Windsurf, Cline, OpenCode, or custom scripts** can delegate heavy coding waves, deep repo research, and adversarial P0/P1/P2 audits to your local `codex` CLI — without fragile MCP polling loops.

## Highlights

- **Universal & Drop-In** — Follows the open Agent Skills layout with zero hardcoded paths; works with any lead agent out of the box.
- **Zero Dependencies** — Pure Python 3.9+ standard library, cross-platform across Windows (UTF-8 + no popup windows + `.cmd`/`.exe`), macOS, and Linux.
- **Least-Privilege Sandboxing** — Explicitly enforces `workspace-write` for coding and `read-only` for audits/reviews, overriding permissive local defaults.
- **KV-Cache Continuity** — Sessions persist by default (`thread_id` printed on startup) so follow-ups and timeout recoveries run via `resume` instead of cold restarts.
- **Built for Real Workloads** — Long wall-clock timeouts (40–60m) + idle watchdog (10–12m), clean process-tree teardown, structured P0/P1/P2 audit schema, parallel `--target-dir` isolation, and optional persistent `codex app-server` daemon (`fork` / live `steer`).

## Quick Start

### 1. Prerequisites
- Python **3.9+**
- Local [`codex`](https://github.com/openai/codex) CLI installed and configured (`~/.codex/config.toml`)

### 2. Install the Skill
Copy or symlink this repository as `codex-delegate` into your agent's skills directory:

| Host Agent | Global Skill Path | Project-Local Path | Optional Rules File |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `~/.gemini/GEMINI.md` |
| **Claude Code** | `~/.claude/skills/codex-delegate/` | `.claude/skills/codex-delegate/` | `~/.claude/CLAUDE.md` |
| **Gemini CLI** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `~/.gemini/GEMINI.md` |
| **Cursor / Windsurf / Cline / OpenCode** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `AGENTS.md` / `.cursor/rules/` |

> **Tip**: Paste [`references/host-agent-rules.md`](./references/host-agent-rules.md) into your host agent's rules file to enforce role division, audit triage (`Accept` / `Downgrade` / `Reject`), and KV-cache discipline automatically.

### 3. Verify Environment
```bash
python scripts/codex_run.py status
python scripts/test_codex_run.py
```

## 5 Daily Commands

Set `S="scripts/codex_run.py"` (or your installed skill script path):

```bash
# 1. Check detected Codex CLI, model, effort, timeouts & backend
python "$S" status

# 2. Multi-file dev wave (workspace-write + isolated build cache)
python "$S" run --mode dev --cwd /path/to/repo --target-dir /path/to/target --prompt-file task.md

# 3. Adversarial P0/P1/P2 code or plan audit (read-only + JSON Schema)
python "$S" run --mode audit --cwd /path/to/repo --prompt-file audit.md

# 4. Read-only codebase research or diff review
python "$S" run --mode research --cwd /path/to/repo --prompt-file research.md

# 5. Resume thread for follow-ups or timeout recovery (preserves cache & sandbox)
python "$S" resume <thread_id> --cwd /path/to/repo --prompt-file followup.md
```

> Pass `--prompt-file -` (or pipe `stdin`) for safe multi-line input, and add `--json-summary` when integrating with scripts or CI.

## Modes at a Glance

| Mode | Sandbox | Wall Timeout | Idle Watchdog | Output |
| :--- | :--- | :--- | :--- | :--- |
| `dev` | `workspace-write` | 60m | 12m | Markdown (`result.md`) |
| `audit` | `read-only` | 50m | 11m | Structured JSON (`audit-report.schema.json`) |
| `plan-review` | `read-only` | 50m | 11m | Structured JSON (`audit-report.schema.json`) |
| `review` | `read-only` | 40m | 10m | Markdown (`result.md`) |
| `research` | `read-only` | 40m | 10m | Markdown (`result.md`) |
| `resume` / `fork` | Inherited (`read-only` fallback) | 50m | 11m | Markdown or `--output-schema` |

<details>
<summary><strong>Advanced: Standing <code>app-server</code> Daemon, <code>fork</code> &amp; Mid-Turn <code>steer</code></strong></summary>

`--backend auto` (default) reuses a local loopback `codex app-server` daemon secured by a random capability token whenever running, and falls back smoothly to `codex exec --json` otherwise.

```bash
# Start a standing local daemon (foreground or `daemon start` detached)
python "$S" daemon run

# Branch an existing thread while reusing prefix cache
python "$S" fork <thread_id> --cwd /path/to/repo --prompt-file alt.md

# Guide an active turn mid-flight
python "$S" steer <thread_id> --prompt "Focus only on error handling in parser.py"
```

</details>

<details>
<summary><strong>Advanced: Optional Context Window &amp; Auto-Compact Overrides</strong></summary>

`run`, `resume`, and `fork` optionally accept `--context-window <tokens>` (`model_context_window`) and `--auto-compact-limit <tokens>` (`model_auto_compact_token_limit`). Omit them to use `~/.codex/config.toml` or model defaults.

> **Important**: Always **confirm the target model's maximum context window first** (run `python "$S" models` to inspect known `ctx=<default>/max=<max>` limits, or check your model/provider docs) before enabling these flags, and keep `--auto-compact-limit` strictly below the effective context window (e.g. ~10% headroom).

```bash
python "$S" run \
  --mode dev \
  --cwd /path/to/repo \
  --model gpt-5.6-sol \
  --context-window 1000000 \
  --auto-compact-limit 900000 \
  --prompt-file task.md
```

</details>

<details>
<summary><strong>Advanced: Environment Variables</strong></summary>

| Variable | Purpose |
| :--- | :--- |
| `CODEX_BIN` | Custom path to `codex` executable |
| `CODEX_RUN_MODEL` | Default model override (falls back to `~/.codex/config.toml`) |
| `CODEX_RUN_EFFORT` | Default reasoning effort (`none` \| `minimal` \| `low` \| `medium` \| `high` \| `xhigh` \| `max` \| `ultra`, or any model-advertised level) |
| `CODEX_RUN_CONTEXT_WINDOW` | Optional default override for `model_context_window` (only set after confirming target model's max context window) |
| `CODEX_RUN_AUTO_COMPACT_LIMIT` | Optional default override for `model_auto_compact_token_limit` (must stay strictly below effective context window) |
| `CODEX_RUN_ARTIFACT_ROOT` | Custom base directory for `progress.log` / `result.md` / `meta.json` |
| `CODEX_RUN_STATE_DIR` | Custom directory for tracked thread and daemon state |

</details>

## Structure

```text
codex-run/
├── SKILL.md                          # Agent Skill specification (read by host agents)
├── README.md                         # English documentation
├── README.zh-CN.md                   # 简体中文文档
├── schemas/
│   └── audit-report.schema.json      # Strict P0/P1/P2 audit JSON Schema
├── scripts/
│   ├── codex_run.py                  # Cross-platform zero-dependency orchestrator
│   └── test_codex_run.py             # Stdlib unit test suite
└── references/
    └── host-agent-rules.md           # Copy-paste collaboration rules for any host agent
```
