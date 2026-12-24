<div align="center">

# codex-run

**让任意 AI 编程 Agent 都能把本机 OpenAI Codex CLI 当作子代理调度干活。**

[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![零依赖](https://img.shields.io/badge/dependencies-zero-2ea44f?style=flat-square)](#)
[![跨平台](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-555?style=flat-square)](#)
[![Agent Skills](https://img.shields.io/badge/standard-Agent%20Skills-7c3aed?style=flat-square)](./SKILL.md)

[English](./README.md) · **简体中文**

</div>

---

`codex-run` 提供了一套开箱即用的通用 [Agent Skill](./SKILL.md) 与轻量级 Python 调度器（[`scripts/codex_run.py`](./scripts/codex_run.py)），让 **Claude Code、Gemini CLI、Antigravity、Cursor、Windsurf、Cline、OpenCode 或自定义脚本** 都能以零轮询、强隔离、可续跑的方式，把多文件开发、并行子模块实现、深度仓内调研与对抗式 P0/P1/P2 审计委派给本机 `codex` CLI。

## 核心特性

- **通用免绑定** — 遵循开放 Agent Skills 目录规范，零硬编码路径，拷贝或软链给任意主控 Agent 即可生效。
- **零第三方依赖** — 纯 Python 3.9+ 标准库实现，原生适配 Windows（强制 UTF-8、无黑框弹窗、兼容 `.cmd`/`.exe`）、macOS 与 Linux。
- **最小权限沙箱** — 按模式强制覆写 `workspace-write`（开发）或 `read-only`（审计/调研），防止误继承本地宽松配置。
- **KV-Cache 续跑复用** — 全模式默认持久化会话，启动首行即打印 `thread_id` 与恢复命令；跟进修改或超时恢复一律 `resume`，无需从头冷启动。
- **工程级防坑** — 宽松总超时（40–60 分钟）+ 空闲看门狗（10–12 分钟）、超时干净清理进程树、内置 P0/P1/P2 结构化审计 Schema、支持并行 `--target-dir` 构建缓存隔离及可选常驻 `codex app-server` 守护进程（支持 `fork` 与运行中 `steer`）。

## 快速开始

### 1. 环境要求
- Python **3.9+**
- 本机已安装并配置好 [`codex`](https://github.com/openai/codex) CLI（自动读取 `~/.codex/config.toml` 默认模型与配置）

### 2. 安装到任意 Agent
将本目录复制或软链接为 `codex-delegate`，放入对应宿主 Agent 的 Skill 目录即可：

| 宿主 Agent | 全局 Skill 目录 | 项目级 Skill 目录 | 可选全局规则文件 |
| :--- | :--- | :--- | :--- |
| **Antigravity** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `~/.gemini/GEMINI.md` |
| **Claude Code** | `~/.claude/skills/codex-delegate/` | `.claude/skills/codex-delegate/` | `~/.claude/CLAUDE.md` |
| **Gemini CLI** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `~/.gemini/GEMINI.md` |
| **Cursor / Windsurf / Cline / OpenCode** | `~/.agents/skills/codex-delegate/` | `.agents/skills/codex-delegate/` | `AGENTS.md` / `.cursor/rules/` |

> **建议**：可将 [`references/host-agent-rules.md`](./references/host-agent-rules.md) 复制进对应规则文件，让主控 Agent 自动遵守角色分工、审计分诊闭环（`Accept` / `Downgrade` / `Reject`）与 KV-Cache 纪律。

### 3. 自检验证
```bash
python scripts/codex_run.py status
python scripts/test_codex_run.py
```

## 日常 5 条常用命令

先将脚本路径记为 `S="scripts/codex_run.py"`（PowerShell：`$S = "scripts\codex_run.py"`）：

```bash
# 1. 查看当前解析的模型、超时策略与执行后端状态
python "$S" status

# 2. 派发内聚多文件开发波次（workspace-write，可选隔离构建缓存目录）
python "$S" run --mode dev --cwd /path/to/repo --target-dir /path/to/target --prompt-file task.md

# 3. 派发对抗式 P0/P1/P2 代码审计或方案评审（read-only + 自动挂载结构化 Schema）
python "$S" run --mode audit --cwd /path/to/repo --prompt-file audit.md

# 4. 只读深挖代码库或审查 Diff（read-only）
python "$S" run --mode research --cwd /path/to/repo --prompt-file research.md

# 5. 续跑同一会话或超时零返工恢复（复用 KV-Cache，自动继承原沙箱权限）
python "$S" resume <thread_id> --cwd /path/to/repo --prompt-file followup.md
```

> 长提示词优先通过 `--prompt-file` 或管道 `stdin`（支持 `--prompt-file -`）传入，彻底避开多平台引号转义问题；脚本/CI 集成可加 `--json-summary` 获取纯 JSON 摘要。

## 模式与默认策略一览

| 模式 | 沙箱权限 | 总超时 | 空闲看门狗 | 输出产物 |
| :--- | :--- | :--- | :--- | :--- |
| `dev` | `workspace-write` | 60 分钟 | 12 分钟 | Markdown（`result.md`） |
| `audit` | `read-only` | 50 分钟 | 11 分钟 | 结构化 JSON（`audit-report.schema.json`） |
| `plan-review` | `read-only` | 50 分钟 | 11 分钟 | 结构化 JSON（`audit-report.schema.json`） |
| `review` | `read-only` | 40 分钟 | 10 分钟 | Markdown（`result.md`） |
| `research` | `read-only` | 40 分钟 | 10 分钟 | Markdown（`result.md`） |
| `resume` / `fork` | 自动继承原线程（未知回退 `read-only`） | 50 分钟 | 11 分钟 | Markdown 或 `--output-schema` |

<details>
<summary><strong>进阶：常驻 <code>app-server</code> 守护进程、分支 <code>fork</code> 与运行中干预 <code>steer</code></strong></summary>

默认 `--backend auto` 会自动探测并复用本地带随机 capability-token 认证的 `codex app-server` 守护进程；若未启动守护进程，则平滑回退到 `codex exec --json`。

```bash
# 启动本地常驻守护进程（前台运行用 daemon run，后台分离用 daemon start）
python "$S" daemon run

# 从现有会话分叉探索新思路（复用前缀缓存）
python "$S" fork <thread_id> --cwd /path/to/repo --prompt-file alt.md

# 对正在执行中的 turn 实时注入纠偏指令
python "$S" steer <thread_id> --prompt "只聚焦排查 parser.py 中的异常处理逻辑"
```

</details>

<details>
<summary><strong>进阶：可选指定上下文长度与自动压缩阈值</strong></summary>

`run`、`resume`、`fork` 支持**可选**参数 `--context-window <tokens>`（对应 Codex 的 `model_context_window`）与 `--auto-compact-limit <tokens>`（对应 `model_auto_compact_token_limit`）；默认不传时沿用 `~/.codex/config.toml` 或 Codex 模型默认上限。

> **注意**：使用前请务必**先明确目标模型的最大上下文窗口**（可运行 `python "$S" models` 查看已知的 `ctx=<默认>/max=<最大>` 上限，或核对模型/供应商文档），避免超出实际支持范围；同时 `--auto-compact-limit` 必须严格小于实际生效的上下文窗口（建议预留约 10% 余量）。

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
<summary><strong>进阶：环境变量配置</strong></summary>

| 环境变量 | 作用 |
| :--- | :--- |
| `CODEX_BIN` | 手动指定 `codex` 可执行文件路径 |
| `CODEX_RUN_MODEL` | 覆写默认模型名（默认读取 `~/.codex/config.toml`） |
| `CODEX_RUN_EFFORT` | 覆写默认推理强度（`none` \| `minimal` \| `low` \| `medium` \| `high` \| `xhigh` \| `max` \| `ultra`，或目标模型支持的任意等级） |
| `CODEX_RUN_CONTEXT_WINDOW` | 可选覆写 `model_context_window`（务必先明确目标模型最大上下文后再设置） |
| `CODEX_RUN_AUTO_COMPACT_LIMIT` | 可选覆写 `model_auto_compact_token_limit`（须严格小于实际生效上下文窗口） |
| `CODEX_RUN_ARTIFACT_ROOT` | 自定义 `progress.log` / `result.md` / `meta.json` 产物根目录 |
| `CODEX_RUN_STATE_DIR` | 自定义线程跟踪与守护进程状态目录 |

</details>

## 目录结构

```text
codex-run/
├── SKILL.md                          # 通用 Agent Skill 规范（供各类宿主 Agent 加载）
├── README.md                         # 英文文档
├── README.zh-CN.md                   # 简体中文文档
├── schemas/
│   └── audit-report.schema.json      # 严格 P0/P1/P2 对抗审计 JSON Schema
├── scripts/
│   ├── codex_run.py                  # 跨平台零依赖核心调度器
│   └── test_codex_run.py             # 标准库单元测试套件
└── references/
    └── host-agent-rules.md           # 可直接复用的通用主控 Agent 协作规则模板
```
