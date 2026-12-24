#!/usr/bin/env python3
"""Universal cross-platform Codex CLI subagent orchestrator for any host AI agent.

Zero third-party dependencies (Python 3.9+ standard library only).
Supports:
  - run         : Launch a persistent Codex session in dev/audit/plan-review/review/research mode.
  - resume      : Resume a persistent Codex thread (reusing KV-cache) with strict sandbox preservation.
  - fork        : Fork an existing Codex thread into a new branch while preserving prefix cache.
  - steer       : Inject live steering guidance into an active turn on a running app-server daemon.
  - daemon      : Manage an optional persistent local `codex app-server` loopback WebSocket daemon.
  - models      : Inspect resolved Codex CLI binary, default model, reasoning effort, and cached models.
  - status      : Inspect environment, mode defaults, backend health, and recent tracked threads.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass, field
import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
import urllib.parse

try:
    import tomllib  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - Python 3.9/3.10 fallback
    tomllib = None  # type: ignore[assignment]


__version__ = "1.0.0"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_TIMEOUT_WALL = 124
EXIT_TIMEOUT_IDLE = 125
EXIT_INTERRUPTED = 130

SCRIPT_PATH = Path(__file__).resolve()
SKILL_DIR = SCRIPT_PATH.parent.parent
DEFAULT_AUDIT_SCHEMA = SKILL_DIR / "schemas" / "audit-report.schema.json"

COMMON_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
SUPPORTED_EFFORTS = COMMON_EFFORTS  # Backwards-compatible alias; --effort accepts any valid model-advertised level.
EFFORT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SUPPORTED_SANDBOXES = ("read-only", "workspace-write")
SUPPORTED_BACKENDS = ("auto", "app-server", "exec")

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|bearer|credential)",
    re.IGNORECASE,
)
NON_SECRET_TOKEN_KEY_RE = re.compile(
    r"^(?:model_auto_compact_token_limit(?:_scope)?|(?:max_|input_|output_|cached_|reasoning_|total_)?tokens?)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ModeSpec:
    name: str
    sandbox: str
    timeout_sec: int
    idle_timeout_sec: int
    default_schema: Optional[Path]
    description: str


MODE_SPECS: Dict[str, ModeSpec] = {
    "dev": ModeSpec(
        name="dev",
        sandbox="workspace-write",
        timeout_sec=3600,
        idle_timeout_sec=720,
        default_schema=None,
        description="Cohesive multi-file implementation and test verification wave.",
    ),
    "audit": ModeSpec(
        name="audit",
        sandbox="read-only",
        timeout_sec=3000,
        idle_timeout_sec=660,
        default_schema=DEFAULT_AUDIT_SCHEMA,
        description="Adversarial read-only P0/P1/P2 audit with structured JSON report.",
    ),
    "plan-review": ModeSpec(
        name="plan-review",
        sandbox="read-only",
        timeout_sec=3000,
        idle_timeout_sec=660,
        default_schema=DEFAULT_AUDIT_SCHEMA,
        description="Adversarial read-only design/plan review with structured P0/P1/P2 report.",
    ),
    "review": ModeSpec(
        name="review",
        sandbox="read-only",
        timeout_sec=2400,
        idle_timeout_sec=600,
        default_schema=None,
        description="Read-only diff or code review.",
    ),
    "research": ModeSpec(
        name="research",
        sandbox="read-only",
        timeout_sec=2400,
        idle_timeout_sec=600,
        default_schema=None,
        description="Read-only deep codebase investigation.",
    ),
}

RESUME_DEFAULT_TIMEOUT_SEC = 3000
RESUME_DEFAULT_IDLE_TIMEOUT_SEC = 660

MAX_STDOUT_PREVIEW_CHARS = 2400
MAX_STDOUT_PREVIEW_LINES = 40


# ---------------------------------------------------------------------------
# Cross-platform helpers
# ---------------------------------------------------------------------------


def ensure_utf8_stdio() -> None:
    """Force UTF-8 stdio on Windows/CP936 environments without crashing on custom streams."""
    for stream_name, errors in (("stdout", "replace"), ("stderr", "replace"), ("stdin", "replace")):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors=errors)
            except Exception:
                pass


def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_stamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def win_no_window_flags() -> int:
    if sys.platform == "win32":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def win_detached_flags() -> int:
    if sys.platform == "win32":
        return (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | win_no_window_flags()
        )
    return 0


def get_codex_home() -> Path:
    env_home = os.environ.get("CODEX_HOME")
    if env_home:
        return Path(env_home).expanduser()
    return Path.home() / ".codex"


def quote_shell_arg(arg: str) -> str:
    """Display-friendly shell quoting for resume hints."""
    if not arg:
        return '""'
    if re.search(r'[\s"\'\\$`]', arg):
        escaped = arg.replace('"', '\\"')
        return f'"{escaped}"'
    return arg


def format_resume_command(
    thread_id: str,
    cwd: str,
    mode: Optional[str] = None,
    script_path: Optional[Path] = None,
    context_window: Optional[int] = None,
    auto_compact_limit: Optional[int] = None,
) -> str:
    sp = script_path or SCRIPT_PATH
    parts = [
        "python",
        quote_shell_arg(str(sp)),
        "resume",
        thread_id,
        "--cwd",
        quote_shell_arg(str(cwd)),
    ]
    if mode and mode in MODE_SPECS:
        parts.extend(["--mode", mode])
    if context_window is not None:
        parts.extend(["--context-window", str(context_window)])
    if auto_compact_limit is not None:
        parts.extend(["--auto-compact-limit", str(auto_compact_limit)])
    parts.extend(["--prompt", '"Continue from where you left off."'])
    return " ".join(parts)


def kill_process_tree(proc: subprocess.Popen[Any], wait_timeout: float = 5.0) -> None:
    """Cleanly terminate a subprocess and all of its descendants without leaving zombies."""
    if proc.poll() is not None:
        return
    pid = proc.pid
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=win_no_window_flags(),
                timeout=3,
                check=False,
            )
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=wait_timeout)
        except Exception:
            pass
    else:
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=min(2.5, wait_timeout))
            return
        except Exception:
            pass
        try:
            pgid = os.getpgid(pid)
            os.killpg(pgid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=wait_timeout)
        except Exception:
            pass


def kill_pid_tree(pid: int) -> None:
    """Terminate an external PID and its child processes."""
    if pid <= 0:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=win_no_window_flags(),
                timeout=3,
                check=False,
            )
        except Exception:
            pass
    else:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(pid), sig)
            except Exception:
                try:
                    os.kill(pid, sig)
                except Exception:
                    return
            time.sleep(0.4)


def parse_env_overrides(raw_items: Optional[Sequence[str]]) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if not raw_items:
        return result
    for item in raw_items:
        if "=" not in item:
            raise ValueError(f"Invalid --env entry (expected KEY=VALUE): {item!r}")
        key, val = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Invalid --env entry with empty key: {item!r}")
        result[key] = val
    return result


def build_subprocess_env(
    extra_env: Optional[Dict[str, str]] = None,
    target_dir: Optional[str] = None,
    base_env: Optional[Dict[str, str]] = None,
) -> Dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if target_dir:
        resolved_target = str(Path(target_dir).expanduser().resolve())
        env.setdefault("CARGO_TARGET_DIR", resolved_target)
        env["CODEX_TARGET_DIR"] = resolved_target
        if extra_env is None or "CARGO_TARGET_DIR" not in extra_env:
            env["CARGO_TARGET_DIR"] = resolved_target
    if extra_env:
        env.update(extra_env)
    return env


# ---------------------------------------------------------------------------
# Minimal TOML fallback parser (Python 3.9 / 3.10) + safe Codex config loader
# ---------------------------------------------------------------------------


def _strip_toml_comment(line: str) -> str:
    in_double = False
    in_single = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif ch == "#" and not in_double and not in_single:
            return line[:idx]
    return line


def _parse_toml_scalar(raw: str) -> Any:
    val = raw.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        if val.startswith('"'):
            try:
                return json.loads(val)
            except Exception:
                return val[1:-1]
        return val[1:-1]
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if re.fullmatch(r"[+-]?\d+", val):
        try:
            return int(val)
        except ValueError:
            pass
    if re.fullmatch(r"[+-]?\d+\.\d+", val):
        try:
            return float(val)
        except ValueError:
            pass
    return val


def _split_toml_table_path(header: str) -> List[str]:
    parts: List[str] = []
    cur: List[str] = []
    in_single = False
    in_double = False
    for ch in header.strip():
        if ch == '"' and not in_single:
            in_double = not in_double
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            continue
        if ch == "." and not in_single and not in_double:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    return [p for p in parts if p]


def parse_toml_fallback(text: str) -> Dict[str, Any]:
    """Lightweight TOML subset parser used only when stdlib tomllib is unavailable (Python 3.9/3.10)."""
    root: Dict[str, Any] = {}
    current: Dict[str, Any] = root
    for raw_line in text.splitlines():
        line = _strip_toml_comment(raw_line).strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]") and not line.startswith("[["):
            path_parts = _split_toml_table_path(line[1:-1])
            target = root
            for part in path_parts:
                nxt = target.get(part)
                if not isinstance(nxt, dict):
                    nxt = {}
                    target[part] = nxt
                target = nxt
            current = target
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip().strip('"').strip("'")
        if key:
            current[key] = _parse_toml_scalar(v)
    return root


def _redact_secrets(obj: Any) -> Any:
    if isinstance(obj, dict):
        clean: Dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            if SECRET_KEY_RE.search(key_str) and not NON_SECRET_TOKEN_KEY_RE.fullmatch(key_str):
                clean[k] = "<redacted>"
            else:
                clean[k] = _redact_secrets(v)
        return clean
    if isinstance(obj, list):
        return [_redact_secrets(item) for item in obj]
    return obj


def _as_positive_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    return None


def validate_positive_int(value: str) -> int:
    """Validate a strictly positive integer CLI argument (e.g. token limits)."""
    cleaned = value.strip()
    if not cleaned or not re.fullmatch(r"\d+", cleaned):
        raise argparse.ArgumentTypeError(f"Expected a positive integer, got {value!r}.")
    parsed = int(cleaned)
    if parsed <= 0:
        raise argparse.ArgumentTypeError(f"Expected a positive integer (> 0), got {value!r}.")
    return parsed


def validate_effort(value: str) -> str:
    """Validate a reasoning effort level without locking out model-specific levels (e.g. none, ultra)."""
    cleaned = value.strip()
    if not cleaned or not EFFORT_NAME_RE.fullmatch(cleaned):
        raise argparse.ArgumentTypeError(
            f"Invalid reasoning effort {value!r}; expected a non-empty identifier such as "
            f"{', '.join(COMMON_EFFORTS)}."
        )
    return cleaned


def _extract_model_details(entries: Iterable[Any]) -> List[Dict[str, Any]]:
    details: List[Dict[str, Any]] = []
    for entry in entries:
        if isinstance(entry, str) and entry.strip():
            details.append(
                {
                    "slug": entry.strip(),
                    "default_effort": None,
                    "supported_efforts": [],
                    "context_window": None,
                    "max_context_window": None,
                    "effective_context_window_percent": None,
                }
            )
        elif isinstance(entry, dict):
            slug = entry.get("slug") or entry.get("id") or entry.get("model") or entry.get("name")
            if not isinstance(slug, str) or not slug.strip():
                continue
            default_eff = entry.get("default_reasoning_level") or entry.get("defaultReasoningEffort")
            raw_levels = (
                entry.get("supported_reasoning_levels")
                or entry.get("supportedReasoningEfforts")
                or entry.get("reasoning_efforts")
                or entry.get("supported_efforts")
                or []
            )
            efforts: List[str] = []
            if isinstance(raw_levels, list):
                for item in raw_levels:
                    if isinstance(item, str) and item.strip():
                        eff = item.strip()
                    elif isinstance(item, dict):
                        val = item.get("effort") or item.get("reasoningEffort") or item.get("level")
                        eff = val.strip() if isinstance(val, str) and val.strip() else ""
                    else:
                        eff = ""
                    if eff and eff not in efforts:
                        efforts.append(eff)
            ctx_window = _as_positive_int(
                entry.get("context_window") if "context_window" in entry else entry.get("contextWindow")
            )
            max_ctx_window = _as_positive_int(
                entry.get("max_context_window") if "max_context_window" in entry else entry.get("maxContextWindow")
            )
            eff_ctx_pct = _as_positive_int(
                entry.get("effective_context_window_percent")
                if "effective_context_window_percent" in entry
                else entry.get("effectiveContextWindowPercent")
            )
            details.append(
                {
                    "slug": slug.strip(),
                    "default_effort": default_eff.strip() if isinstance(default_eff, str) and default_eff.strip() else None,
                    "supported_efforts": efforts,
                    "context_window": ctx_window,
                    "max_context_window": max_ctx_window,
                    "effective_context_window_percent": eff_ctx_pct,
                }
            )
    return details


def load_codex_config(codex_home: Optional[Path] = None) -> Dict[str, Any]:
    """Load non-secret Codex configuration defaults from ~/.codex/config.toml."""
    home = codex_home or get_codex_home()
    config_path = home / "config.toml"
    parsed: Dict[str, Any] = {}
    if config_path.is_file():
        raw_text = config_path.read_text(encoding="utf-8", errors="replace")
        if tomllib is not None:
            try:
                parsed = tomllib.loads(raw_text)
            except Exception:
                parsed = parse_toml_fallback(raw_text)
        else:
            parsed = parse_toml_fallback(raw_text)

    safe = _redact_secrets(parsed)
    provider_id = safe.get("model_provider")
    providers = safe.get("model_providers") if isinstance(safe.get("model_providers"), dict) else {}
    active_provider = providers.get(provider_id) if isinstance(provider_id, str) else None

    cached_model_details: List[Dict[str, Any]] = []
    cache_path = home / "models_cache.json"
    if cache_path.is_file():
        try:
            cache_data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
            raw_models = cache_data.get("models")
            if isinstance(raw_models, list):
                cached_model_details = _extract_model_details(raw_models)
        except Exception:
            pass
    cached_models = [m["slug"] for m in cached_model_details]

    return {
        "codex_home": str(home),
        "config_path": str(config_path),
        "config_exists": config_path.is_file(),
        "model": safe.get("model") if isinstance(safe.get("model"), str) else None,
        "model_provider": provider_id if isinstance(provider_id, str) else None,
        "provider_name": active_provider.get("name") if isinstance(active_provider, dict) else None,
        "provider_wire_api": active_provider.get("wire_api") if isinstance(active_provider, dict) else None,
        "provider_requires_openai_auth": (
            active_provider.get("requires_openai_auth")
            if isinstance(active_provider, dict)
            else None
        ),
        "model_reasoning_effort": (
            safe.get("model_reasoning_effort")
            if isinstance(safe.get("model_reasoning_effort"), str)
            else None
        ),
        "model_context_window": _as_positive_int(safe.get("model_context_window")),
        "model_auto_compact_token_limit": _as_positive_int(safe.get("model_auto_compact_token_limit")),
        "config_sandbox_mode": (
            safe.get("sandbox_mode") if isinstance(safe.get("sandbox_mode"), str) else None
        ),
        "config_approval_policy": (
            safe.get("approval_policy") if isinstance(safe.get("approval_policy"), str) else None
        ),
        "cached_models": cached_models,
        "cached_model_details": cached_model_details,
    }


def resolve_model_and_effort(
    cli_model: Optional[str],
    cli_effort: Optional[str],
    config: Dict[str, Any],
) -> Tuple[Optional[str], Optional[str]]:
    model = (
        cli_model
        or os.environ.get("CODEX_RUN_MODEL")
        or os.environ.get("CODEX_DELEGATE_MODEL")
        or os.environ.get("CODEX_MODEL")
        or config.get("model")
    )
    effort = (
        cli_effort
        or os.environ.get("CODEX_RUN_EFFORT")
        or os.environ.get("CODEX_DELEGATE_EFFORT")
        or os.environ.get("CODEX_EFFORT")
        or config.get("model_reasoning_effort")
    )
    return (model.strip() if isinstance(model, str) and model.strip() else None), (
        effort.strip() if isinstance(effort, str) and effort.strip() else None
    )


def _parse_env_positive_int(env_names: Sequence[str]) -> Optional[int]:
    for name in env_names:
        raw = os.environ.get(name)
        if raw is None or not raw.strip():
            continue
        cleaned = raw.strip()
        if not re.fullmatch(r"\d+", cleaned) or int(cleaned) <= 0:
            raise ValueError(f"Invalid {name}={raw!r}: expected a positive integer (> 0).")
        return int(cleaned)
    return None


def resolve_context_limits(
    cli_context_window: Optional[int],
    cli_auto_compact_limit: Optional[int],
) -> Tuple[Optional[int], Optional[int]]:
    """Resolve optional per-run context window and auto-compact token limit overrides.

    Precedence: CLI flag > CODEX_RUN_* env > CODEX_DELEGATE_* env > None (use Codex/config default).
    """
    if cli_context_window is not None:
        if isinstance(cli_context_window, bool) or not isinstance(cli_context_window, int) or cli_context_window <= 0:
            raise ValueError(f"--context-window must be a positive integer, got {cli_context_window!r}.")
        ctx_window: Optional[int] = cli_context_window
    else:
        ctx_window = _parse_env_positive_int(("CODEX_RUN_CONTEXT_WINDOW", "CODEX_DELEGATE_CONTEXT_WINDOW"))

    if cli_auto_compact_limit is not None:
        if (
            isinstance(cli_auto_compact_limit, bool)
            or not isinstance(cli_auto_compact_limit, int)
            or cli_auto_compact_limit <= 0
        ):
            raise ValueError(f"--auto-compact-limit must be a positive integer, got {cli_auto_compact_limit!r}.")
        compact_limit: Optional[int] = cli_auto_compact_limit
    else:
        compact_limit = _parse_env_positive_int(
            ("CODEX_RUN_AUTO_COMPACT_LIMIT", "CODEX_DELEGATE_AUTO_COMPACT_LIMIT")
        )

    if ctx_window is not None and compact_limit is not None and compact_limit >= ctx_window:
        raise ValueError(
            f"--auto-compact-limit ({compact_limit}) must be strictly less than "
            f"--context-window ({ctx_window}) to leave headroom for compaction and output."
        )
    return ctx_window, compact_limit


def check_context_limit_warnings(
    model: Optional[str],
    context_window: Optional[int],
    auto_compact_limit: Optional[int],
    config: Dict[str, Any],
) -> List[str]:
    """Emit advisory warnings when optional context overrides exceed cached model bounds."""
    if context_window is None and auto_compact_limit is None:
        return []
    if not model:
        return []
    details = config.get("cached_model_details")
    if not isinstance(details, list):
        return []
    matched = next((m for m in details if isinstance(m, dict) and m.get("slug") == model), None)
    if not matched:
        return []

    warnings: List[str] = []
    cached_default = _as_positive_int(matched.get("context_window"))
    cached_max = _as_positive_int(matched.get("max_context_window"))
    known_cap = cached_max or cached_default

    if context_window is not None and known_cap is not None and context_window > known_cap:
        warnings.append(
            f"--context-window={context_window} exceeds cached max_context_window={known_cap} "
            f"for model '{model}' (default={cached_default or 'unknown'}); "
            "Codex or the provider may clamp the effective window. Verify the model's real max context first."
        )
    effective_ceiling = (
        context_window
        if context_window is not None
        else (_as_positive_int(config.get("model_context_window")) or cached_default)
    )
    if auto_compact_limit is not None:
        if known_cap is not None and auto_compact_limit >= known_cap:
            warnings.append(
                f"--auto-compact-limit={auto_compact_limit} is >= cached max_context_window={known_cap} "
                f"for model '{model}'; auto-compaction may not trigger before hitting the ceiling."
            )
        elif effective_ceiling is not None and auto_compact_limit >= effective_ceiling:
            warnings.append(
                f"--auto-compact-limit={auto_compact_limit} is >= effective context window ({effective_ceiling}) "
                f"for model '{model}'; set --context-window higher or lower --auto-compact-limit."
            )
    return warnings


# ---------------------------------------------------------------------------
# Codex CLI resolution & probing
# ---------------------------------------------------------------------------


def resolve_codex_binary() -> Optional[str]:
    override = os.environ.get("CODEX_BIN")
    if override and Path(override).is_file():
        return str(Path(override).resolve())

    found = shutil.which("codex")
    if found:
        p = Path(found)
        if sys.platform == "win32" and p.suffix.lower() in (".cmd", ".bat"):
            sibling_exe = p.with_suffix(".exe")
            if sibling_exe.is_file():
                return str(sibling_exe)
        return str(p)

    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe",
            Path(os.environ.get("APPDATA", "")) / "npm" / "codex.cmd",
        ]
        for cand in candidates:
            if cand.is_file():
                return str(cand)
    return None


def build_codex_argv(codex_bin: str, codex_args: Sequence[str], platform: Optional[str] = None) -> List[str]:
    plat = platform or sys.platform
    if plat == "win32" and codex_bin.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        return [comspec, "/d", "/c", codex_bin, *codex_args]
    return [codex_bin, *codex_args]


def probe_codex_cli(codex_bin: Optional[str]) -> Dict[str, Any]:
    if not codex_bin:
        return {
            "found": False,
            "path": None,
            "version": None,
            "supports_exec_json": False,
            "supports_app_server": False,
            "error": "codex binary not found in PATH or standard install locations",
        }
    info: Dict[str, Any] = {
        "found": True,
        "path": codex_bin,
        "version": None,
        "supports_exec_json": False,
        "supports_app_server": False,
        "error": None,
    }
    try:
        res = subprocess.run(
            build_codex_argv(codex_bin, ["--version"]),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=win_no_window_flags(),
            timeout=8,
            check=False,
        )
        if res.returncode == 0:
            info["version"] = (res.stdout.strip() or res.stderr.strip()).splitlines()[0]
        else:
            info["error"] = (res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}")[:300]
            return info
    except Exception as exc:
        info["error"] = str(exc)
        return info

    for subargs, key, needle in (
        (["exec", "--help"], "supports_exec_json", "--json"),
        (["app-server", "--help"], "supports_app_server", "--listen"),
    ):
        try:
            r = subprocess.run(
                build_codex_argv(codex_bin, subargs),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=win_no_window_flags(),
                timeout=8,
                check=False,
            )
            combined = f"{r.stdout}\n{r.stderr}"
            info[key] = r.returncode == 0 and needle in combined
        except Exception:
            info[key] = False
    return info


# ---------------------------------------------------------------------------
# Lightweight persistent state store (threads & daemon info)
# ---------------------------------------------------------------------------


class StateStore:
    def __init__(self, state_dir: Optional[Path] = None) -> None:
        if state_dir is not None:
            self.state_dir = state_dir
        elif os.environ.get("CODEX_RUN_STATE_DIR"):
            self.state_dir = Path(os.environ["CODEX_RUN_STATE_DIR"]).expanduser()
        else:
            preferred = get_codex_home() / "codex-run-state"
            try:
                preferred.mkdir(parents=True, exist_ok=True)
                self.state_dir = preferred
            except OSError:
                self.state_dir = Path(tempfile.gettempdir()) / "codex-run-state"
        self.state_dir.mkdir(parents=True, exist_ok=True)

    @property
    def threads_path(self) -> Path:
        return self.state_dir / "threads.json"

    @property
    def daemon_path(self) -> Path:
        return self.state_dir / "daemon.json"

    @property
    def daemon_token_path(self) -> Path:
        return self.state_dir / "daemon.token"

    def _read_json(self, path: Path) -> Dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_json_atomic(self, path: Path, payload: Dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".{os.getpid()}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, path)

    def get_thread(self, thread_id: str) -> Optional[Dict[str, Any]]:
        data = self._read_json(self.threads_path)
        rec = data.get(thread_id)
        return rec if isinstance(rec, dict) else None

    def list_threads(self, limit: int = 10) -> List[Dict[str, Any]]:
        data = self._read_json(self.threads_path)
        items: List[Dict[str, Any]] = []
        for tid, rec in data.items():
            if isinstance(rec, dict):
                merged = dict(rec)
                merged["thread_id"] = tid
                items.append(merged)
        items.sort(key=lambda r: str(r.get("updated_at", "")), reverse=True)
        return items[:limit]

    def upsert_thread(self, thread_id: str, updates: Dict[str, Any]) -> None:
        if not thread_id:
            return
        data = self._read_json(self.threads_path)
        rec = data.get(thread_id)
        if not isinstance(rec, dict):
            rec = {}
        rec.update(updates)
        rec["updated_at"] = utc_now_iso()
        data[thread_id] = rec
        # Keep most recent 200 entries to prevent unbounded growth.
        if len(data) > 200:
            ordered = sorted(
                data.items(),
                key=lambda kv: str(kv[1].get("updated_at", "")) if isinstance(kv[1], dict) else "",
                reverse=True,
            )
            data = dict(ordered[:200])
        try:
            self._write_json_atomic(self.threads_path, data)
        except OSError:
            pass

    def get_daemon(self) -> Optional[Dict[str, Any]]:
        data = self._read_json(self.daemon_path)
        return data if data.get("url") and data.get("pid") else None

    def save_daemon(self, info: Dict[str, Any]) -> None:
        self._write_json_atomic(self.daemon_path, info)

    def clear_daemon(self) -> None:
        for p in (self.daemon_path, self.daemon_token_path):
            try:
                if p.exists():
                    p.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Artifact & progress tracking
# ---------------------------------------------------------------------------


@dataclass
class TokenStats:
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_output_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def cache_hit_pct(self) -> Optional[float]:
        if self.input_tokens <= 0:
            return None
        if self.cached_input_tokens <= self.input_tokens:
            return round((self.cached_input_tokens / self.input_tokens) * 100.0, 1)
        return round((self.cached_input_tokens / (self.input_tokens + self.cached_input_tokens)) * 100.0, 1)

    def update_from_dict(self, usage: Dict[str, Any]) -> None:
        if not isinstance(usage, dict):
            return
        in_tok = usage.get("input_tokens", usage.get("inputTokens"))
        cached = usage.get("cached_input_tokens", usage.get("cachedInputTokens"))
        out_tok = usage.get("output_tokens", usage.get("outputTokens"))
        reason = usage.get("reasoning_output_tokens", usage.get("reasoningOutputTokens"))
        if isinstance(in_tok, int):
            self.input_tokens = in_tok
        if isinstance(cached, int):
            self.cached_input_tokens = cached
        if isinstance(out_tok, int):
            self.output_tokens = out_tok
        if isinstance(reason, int):
            self.reasoning_output_tokens = reason

    def format_compact(self) -> str:
        hit = self.cache_hit_pct
        hit_str = f"{hit:.1f}%" if hit is not None else "n/a"
        parts = [
            f"in={self.input_tokens}",
            f"cached={self.cached_input_tokens} ({hit_str})",
            f"out={self.output_tokens}",
        ]
        if self.reasoning_output_tokens:
            parts.append(f"reasoning={self.reasoning_output_tokens}")
        return ", ".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "reasoning_output_tokens": self.reasoning_output_tokens,
            "total_tokens": self.total_tokens,
            "cache_hit_pct": self.cache_hit_pct,
        }


class RunArtifacts:
    def __init__(self, mode: str, artifact_dir: Optional[str] = None) -> None:
        if artifact_dir:
            self.root = Path(artifact_dir).expanduser().resolve()
        else:
            env_root = os.environ.get("CODEX_RUN_ARTIFACT_ROOT")
            base = (
                Path(env_root).expanduser().resolve()
                if env_root
                else Path(tempfile.gettempdir()) / "codex-delegate"
            )
            slug = f"{local_stamp()}-{mode}-{secrets.token_hex(3)}"
            self.root = base / slug
        self.root.mkdir(parents=True, exist_ok=True)
        self.progress_log = self.root / "progress.log"
        self.result_md = self.root / "result.md"
        self.stderr_log = self.root / "stderr.log"
        self.meta_json = self.root / "meta.json"
        self._lock = threading.Lock()
        # Create empty files early so observers can tail progress.log immediately.
        self.progress_log.write_text("", encoding="utf-8")

    def log_progress(self, message: str) -> None:
        line = f"[{utc_now_iso()}] {message.rstrip()}\n"
        with self._lock:
            with self.progress_log.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()

    def append_stderr(self, line: str) -> None:
        with self._lock:
            with self.stderr_log.open("a", encoding="utf-8") as fh:
                fh.write(line if line.endswith("\n") else line + "\n")
                fh.flush()

    def write_result(self, text: str) -> None:
        self.result_md.write_text(text, encoding="utf-8")

    def read_result(self) -> str:
        if not self.result_md.is_file():
            return ""
        return self.result_md.read_text(encoding="utf-8", errors="replace")

    def write_meta(self, meta: Dict[str, Any]) -> None:
        self.meta_json.write_text(
            json.dumps(meta, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


@dataclass
class RunResult:
    status: str  # completed | failed | timeout_wall | timeout_idle | interrupted
    exit_code: int
    backend: str
    mode: str
    sandbox: str
    cwd: str
    model: Optional[str]
    effort: Optional[str]
    thread_id: Optional[str]
    turn_id: Optional[str]
    elapsed_sec: float
    tokens: TokenStats
    artifacts: RunArtifacts
    error_message: Optional[str] = None
    commands_run: int = 0
    files_changed: int = 0
    schema_path: Optional[str] = None
    context_window: Optional[int] = None
    auto_compact_limit: Optional[int] = None

    def to_summary_dict(self) -> Dict[str, Any]:
        resume_cmd = (
            format_resume_command(
                self.thread_id,
                self.cwd,
                self.mode,
                context_window=self.context_window,
                auto_compact_limit=self.auto_compact_limit,
            )
            if self.thread_id
            else None
        )
        return {
            "status": self.status,
            "exit_code": self.exit_code,
            "backend": self.backend,
            "mode": self.mode,
            "sandbox": self.sandbox,
            "cwd": self.cwd,
            "model": self.model,
            "effort": self.effort,
            "context_window": self.context_window,
            "auto_compact_limit": self.auto_compact_limit,
            "thread_id": self.thread_id,
            "turn_id": self.turn_id,
            "elapsed_sec": round(self.elapsed_sec, 2),
            "commands_run": self.commands_run,
            "files_changed": self.files_changed,
            "tokens": self.tokens.to_dict(),
            "schema_path": self.schema_path,
            "artifact_dir": str(self.artifacts.root),
            "progress_log": str(self.artifacts.progress_log),
            "result_md": str(self.artifacts.result_md),
            "meta_json": str(self.artifacts.meta_json),
            "error_message": self.error_message,
            "resume_cmd": resume_cmd,
        }


# ---------------------------------------------------------------------------
# Pure JSONL event parser for `codex exec --json`
# ---------------------------------------------------------------------------


@dataclass
class ParsedEvent:
    kind: str  # thread_started | turn_started | turn_completed | turn_failed | command | file_change | agent_message | reasoning | tool | error | unknown
    thread_id: Optional[str] = None
    turn_id: Optional[str] = None
    text: Optional[str] = None
    summary: Optional[str] = None
    usage: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    command_completed: bool = False
    files_changed_count: int = 0


def _extract_text_from_item(item: Dict[str, Any]) -> str:
    txt = item.get("text")
    if isinstance(txt, str):
        return txt
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: List[str] = []
        for part in content:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict):
                t = part.get("text")
                if isinstance(t, str):
                    chunks.append(t)
        return "\n".join(chunks)
    return ""


def _truncate_oneline(text: str, limit: int = 160) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3] + "..."


def parse_exec_event(line: str) -> Optional[ParsedEvent]:
    """Parse a single JSONL line emitted by `codex exec --json` into a normalized event."""
    stripped = line.strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
    except json.JSONDecodeError:
        return ParsedEvent(kind="unknown", summary=f"raw: {_truncate_oneline(stripped, 180)}")

    if not isinstance(obj, dict):
        return ParsedEvent(kind="unknown", summary=f"raw: {_truncate_oneline(stripped, 180)}")

    ev_type = str(obj.get("type") or "")

    # Thread start
    if ev_type in ("thread.started", "session.started", "thread_started"):
        tid = (
            obj.get("thread_id")
            or obj.get("threadId")
            or obj.get("session_id")
            or (obj.get("thread") or {}).get("id")
        )
        return ParsedEvent(
            kind="thread_started",
            thread_id=str(tid) if tid else None,
            summary=f"thread.started thread_id={tid}",
        )

    # Turn lifecycle
    if ev_type == "turn.started":
        turn_id = obj.get("turn_id") or obj.get("turnId") or (obj.get("turn") or {}).get("id")
        return ParsedEvent(
            kind="turn_started",
            turn_id=str(turn_id) if turn_id else None,
            summary="turn.started",
        )

    if ev_type == "turn.completed":
        usage = obj.get("usage")
        return ParsedEvent(
            kind="turn_completed",
            usage=usage if isinstance(usage, dict) else None,
            summary="turn.completed",
        )

    if ev_type == "turn.failed":
        err = obj.get("error")
        msg = err.get("message") if isinstance(err, dict) else str(err or "turn failed")
        return ParsedEvent(kind="turn_failed", error=str(msg), summary=f"turn.failed: {msg}")

    if ev_type == "error":
        msg = obj.get("message") or (
            obj.get("error", {}).get("message") if isinstance(obj.get("error"), dict) else obj.get("error")
        )
        return ParsedEvent(kind="error", error=str(msg or "unknown error"), summary=f"error: {msg}")

    # Item events
    if ev_type in ("item.started", "item.updated", "item.completed"):
        phase = ev_type.split(".", 1)[1]
        item = obj.get("item")
        if not isinstance(item, dict):
            return ParsedEvent(kind="unknown", summary=ev_type)
        itype = str(item.get("type") or "")

        if itype in ("agent_message", "agentMessage"):
            text = _extract_text_from_item(item)
            if phase == "completed" and text:
                return ParsedEvent(
                    kind="agent_message",
                    text=text,
                    summary=f"agent_message completed ({len(text)} chars)",
                )
            return ParsedEvent(kind="unknown", summary=f"agent_message {phase}")

        if itype in ("command_execution", "commandExecution"):
            cmd = _truncate_oneline(str(item.get("command") or ""), 140)
            status = item.get("status") or phase
            exit_code = item.get("exit_code", item.get("exitCode"))
            if phase == "completed":
                suffix = f" exit={exit_code}" if exit_code is not None else ""
                return ParsedEvent(
                    kind="command",
                    command_completed=True,
                    summary=f"cmd done ({status}{suffix}): {cmd}",
                )
            return ParsedEvent(kind="command", summary=f"cmd {phase}: {cmd}")

        if itype in ("file_change", "fileChange"):
            changes = item.get("changes")
            paths: List[str] = []
            if isinstance(changes, list):
                for ch in changes:
                    if isinstance(ch, dict) and ch.get("path"):
                        kind = ch.get("kind") or ch.get("type") or "edit"
                        paths.append(f"{kind}:{ch['path']}")
            if phase == "completed":
                preview = ", ".join(paths[:6]) + (f" (+{len(paths) - 6})" if len(paths) > 6 else "")
                return ParsedEvent(
                    kind="file_change",
                    files_changed_count=len(paths) or 1,
                    summary=f"file_change ({len(paths)}): {preview or 'updated'}",
                )
            return ParsedEvent(kind="file_change", summary=f"file_change {phase}")

        if itype == "reasoning":
            text = _extract_text_from_item(item)
            if not text and isinstance(item.get("summary"), list):
                text = " ".join(str(s) for s in item["summary"])
            if text:
                return ParsedEvent(kind="reasoning", summary=f"reasoning: {_truncate_oneline(text, 140)}")
            return None

        if itype in ("mcp_tool_call", "mcpToolCall", "web_search", "webSearch", "todo_list", "plan"):
            detail = item.get("tool") or item.get("query") or _truncate_oneline(_extract_text_from_item(item), 120)
            return ParsedEvent(kind="tool", summary=f"{itype} {phase}: {detail}")

        if itype == "error":
            msg = item.get("message") or _extract_text_from_item(item) or "item error"
            return ParsedEvent(kind="warning", summary=f"item.notice: {_truncate_oneline(str(msg), 200)}")

    return ParsedEvent(kind="unknown", summary=f"event: {ev_type or 'unknown'}")


# ---------------------------------------------------------------------------
# Exec argv builder (pure & unit-testable)
# ---------------------------------------------------------------------------


def build_exec_args(
    action: str,  # run | resume | fork
    cwd: str,
    sandbox: str,
    result_path: Path,
    model: Optional[str] = None,
    effort: Optional[str] = None,
    schema_path: Optional[Path] = None,
    thread_id: Optional[str] = None,
    add_dirs: Optional[Sequence[str]] = None,
    target_dir: Optional[str] = None,
    skip_git_repo_check: bool = True,
    context_window: Optional[int] = None,
    auto_compact_limit: Optional[int] = None,
) -> List[str]:
    """Assemble safe `codex exec` arguments. Never adds `--ephemeral`; reads prompt from stdin (`-`)."""
    if action not in ("run", "resume", "fork"):
        raise ValueError(f"Unsupported exec action: {action}")
    if sandbox not in SUPPORTED_SANDBOXES:
        raise ValueError(f"Unsupported sandbox mode: {sandbox}")
    if action in ("resume", "fork") and not thread_id:
        raise ValueError(f"thread_id is required for action={action}")
    if context_window is not None and (
        isinstance(context_window, bool) or not isinstance(context_window, int) or context_window <= 0
    ):
        raise ValueError(f"context_window must be a positive integer, got {context_window!r}")
    if auto_compact_limit is not None and (
        isinstance(auto_compact_limit, bool) or not isinstance(auto_compact_limit, int) or auto_compact_limit <= 0
    ):
        raise ValueError(f"auto_compact_limit must be a positive integer, got {auto_compact_limit!r}")
    if context_window is not None and auto_compact_limit is not None and auto_compact_limit >= context_window:
        raise ValueError(
            f"auto_compact_limit ({auto_compact_limit}) must be strictly less than context_window ({context_window})"
        )

    resolved_cwd = str(Path(cwd).expanduser().resolve())
    writable_dirs: List[str] = []
    if sandbox == "workspace-write":
        for d in add_dirs or ():
            p = str(Path(d).expanduser().resolve())
            if p not in writable_dirs:
                writable_dirs.append(p)
        if target_dir:
            p = str(Path(target_dir).expanduser().resolve())
            if p not in writable_dirs:
                writable_dirs.append(p)

    # Parent `codex exec` options valid for run, resume, and fork:
    args: List[str] = [
        "exec",
        "-C",
        resolved_cwd,
        "-s",
        sandbox,
    ]
    for wdir in writable_dirs:
        args.extend(["--add-dir", wdir])

    if action in ("resume", "fork"):
        args.append(action)

    # Options valid on both top-level `exec` and `exec resume`/`exec fork`:
    args.extend(["--json", "-o", str(result_path)])
    args.extend(["-c", 'approval_policy="never"'])
    args.extend(["-c", f'sandbox_mode="{sandbox}"'])
    if model:
        args.extend(["-m", model])
    if effort:
        args.extend(["-c", f"model_reasoning_effort={json.dumps(effort)}"])
    if context_window is not None:
        args.extend(["-c", f"model_context_window={context_window}"])
    if auto_compact_limit is not None:
        args.extend(["-c", f"model_auto_compact_token_limit={auto_compact_limit}"])
    if schema_path:
        args.extend(["--output-schema", str(schema_path)])
    if skip_git_repo_check:
        args.append("--skip-git-repo-check")

    if action in ("resume", "fork"):
        assert thread_id is not None
        args.append(thread_id)
    # Trailing "-" instructs Codex to read the full prompt safely from stdin (no shell escaping issues).
    args.append("-")
    return args


# ---------------------------------------------------------------------------
# Pure-stdlib RFC 6455 WebSocket client (for persistent `codex app-server`)
# ---------------------------------------------------------------------------


class WebSocketError(RuntimeError):
    pass


def encode_ws_frame(opcode: int, payload: bytes, mask_key: Optional[bytes] = None) -> bytes:
    """Encode a client-to-server masked RFC 6455 frame."""
    mask = mask_key if mask_key is not None else os.urandom(4)
    if len(mask) != 4:
        raise ValueError("mask_key must be exactly 4 bytes")
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked


def decode_ws_frame(reader: Callable[[int], bytes]) -> Tuple[bool, int, bytes]:
    """Decode one RFC 6455 frame from a byte reader. Returns (fin, opcode, payload)."""
    b12 = reader(2)
    fin = bool(b12[0] & 0x80)
    opcode = b12[0] & 0x0F
    masked = bool(b12[1] & 0x80)
    plen = b12[1] & 0x7F
    if plen == 126:
        plen = struct.unpack("!H", reader(2))[0]
    elif plen == 127:
        plen = struct.unpack("!Q", reader(8))[0]
    mask = reader(4) if masked else None
    payload = reader(plen) if plen > 0 else b""
    if mask is not None:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return fin, opcode, payload


class WebSocketClient:
    """Minimal stdlib-only RFC 6455 client for local ws://127.0.0.1:<port> app-server."""

    def __init__(self, sock: socket.socket, leftover: bytes = b"") -> None:
        self._sock = sock
        self._buf = bytearray(leftover)
        self._closed = False

    @classmethod
    def connect(
        cls,
        url: str,
        bearer_token: Optional[str] = None,
        timeout: float = 3.0,
    ) -> "WebSocketClient":
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "ws":
            raise WebSocketError(f"Only ws:// loopback URLs are supported, got: {url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        sock = socket.create_connection((host, port), timeout=timeout)
        sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        headers = [
            f"GET {path} HTTP/1.1",
            f"Host: {host}:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if bearer_token:
            headers.append(f"Authorization: Bearer {bearer_token}")
        req = ("\r\n".join(headers) + "\r\n\r\n").encode("ascii")
        sock.sendall(req)

        raw = bytearray()
        while b"\r\n\r\n" not in raw:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise WebSocketError("Connection closed during WebSocket handshake")
            raw.extend(chunk)
            if len(raw) > 65536:
                sock.close()
                raise WebSocketError("WebSocket handshake header too large")

        head_end = raw.index(b"\r\n\r\n")
        head_text = bytes(raw[:head_end]).decode("iso-8859-1", errors="replace")
        leftover = bytes(raw[head_end + 4 :])
        lines = head_text.split("\r\n")
        if not lines or "101" not in lines[0]:
            sock.close()
            raise WebSocketError(f"WebSocket upgrade rejected: {lines[0] if lines else 'empty'}")

        resp_headers: Dict[str, str] = {}
        for hline in lines[1:]:
            if ":" in hline:
                hk, hv = hline.split(":", 1)
                resp_headers[hk.strip().lower()] = hv.strip()
        actual_accept = resp_headers.get("sec-websocket-accept")
        if actual_accept and actual_accept != expected_accept:
            sock.close()
            raise WebSocketError("Sec-WebSocket-Accept mismatch")

        return cls(sock, leftover=leftover)

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise EOFError("WebSocket closed by peer")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def send_text(self, text: str) -> None:
        if self._closed:
            raise WebSocketError("WebSocket already closed")
        self._sock.sendall(encode_ws_frame(0x1, text.encode("utf-8")))

    def recv_text(self, timeout: float = 1.0) -> Optional[str]:
        """Receive one text message. Returns None if no frame starts within timeout."""
        fragments: List[bytes] = []
        while True:
            if not self._buf:
                wait_s = 10.0 if fragments else timeout
                if hasattr(self._sock, "fileno"):
                    ready, _, _ = select.select([self._sock], [], [], wait_s)
                    if not ready:
                        if fragments:
                            raise TimeoutError("Timed out waiting for WebSocket continuation frame")
                        return None
            self._sock.settimeout(15.0)
            fin, opcode, payload = decode_ws_frame(self._read_exact)
            if opcode == 0x8:  # close
                self.close()
                raise EOFError("WebSocket close frame received")
            if opcode == 0x9:  # ping -> respond pong
                try:
                    self._sock.sendall(encode_ws_frame(0xA, payload))
                except OSError:
                    pass
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode in (0x1, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")
            else:
                # Ignore binary/non-text frames cleanly
                continue

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.sendall(encode_ws_frame(0x8, b""))
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# App-Server JSON-RPC v2 transport (WebSocket daemon or stdio fallback)
# ---------------------------------------------------------------------------


class JsonRpcTransport:
    def send_msg(self, obj: Dict[str, Any]) -> None:
        raise NotImplementedError

    def recv_msg(self, timeout: float = 0.5) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class WebSocketJsonRpcTransport(JsonRpcTransport):
    def __init__(self, ws: WebSocketClient) -> None:
        self._ws = ws

    def send_msg(self, obj: Dict[str, Any]) -> None:
        self._ws.send_text(json.dumps(obj, ensure_ascii=False))

    def recv_msg(self, timeout: float = 0.5) -> Optional[Dict[str, Any]]:
        raw = self._ws.recv_text(timeout=timeout)
        if raw is None:
            return None
        return json.loads(raw)

    def close(self) -> None:
        self._ws.close()


class StdioJsonRpcTransport(JsonRpcTransport):
    def __init__(self, proc: subprocess.Popen[str], artifacts: Optional[RunArtifacts] = None) -> None:
        self._proc = proc
        self._q: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._artifacts = artifacts

        def _read_stdout() -> None:
            assert proc.stdout is not None
            try:
                for line in proc.stdout:
                    stripped = line.strip()
                    if stripped:
                        self._q.put(("line", stripped))
            finally:
                self._q.put(("eof", None))

        def _read_stderr() -> None:
            if proc.stderr is None:
                return
            for line in proc.stderr:
                if self._artifacts is not None:
                    self._artifacts.append_stderr(line)

        self._t_out = threading.Thread(target=_read_stdout, daemon=True)
        self._t_err = threading.Thread(target=_read_stderr, daemon=True)
        self._t_out.start()
        self._t_err.start()

    def send_msg(self, obj: Dict[str, Any]) -> None:
        if self._proc.stdin is None:
            raise RuntimeError("app-server stdin closed")
        self._proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def recv_msg(self, timeout: float = 0.5) -> Optional[Dict[str, Any]]:
        try:
            kind, payload = self._q.get(timeout=timeout)
        except queue.Empty:
            return None
        if kind == "eof":
            raise EOFError("app-server stdio closed")
        return json.loads(payload)

    def close(self) -> None:
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
        except Exception:
            pass
        kill_process_tree(self._proc)
        for t in (self._t_out, self._t_err):
            t.join(timeout=1.0)
        for stream in (self._proc.stdout, self._proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


class AppServerClient:
    """Thin JSON-RPC 2.0 client speaking Codex app-server v2 protocol."""

    def __init__(self, transport: JsonRpcTransport) -> None:
        self._transport = transport
        self._next_id = 1
        self.pending_notifications: List[Dict[str, Any]] = []

    def close(self) -> None:
        self._transport.close()

    def notify(self, method: str, params: Optional[Dict[str, Any]] = None) -> None:
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._transport.send_msg(msg)

    def request(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._transport.send_msg(msg)

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, min(0.5, deadline - time.monotonic()))
            incoming = self._transport.recv_msg(timeout=remaining)
            if incoming is None:
                continue
            if incoming.get("id") == req_id:
                if "error" in incoming and incoming["error"] is not None:
                    err = incoming["error"]
                    detail = err.get("message") if isinstance(err, dict) else str(err)
                    raise RuntimeError(f"app-server {method} error: {detail}")
                res = incoming.get("result")
                return res if isinstance(res, dict) else {}
            self.pending_notifications.append(incoming)
        raise TimeoutError(f"Timed out waiting for app-server response to {method}")

    def initialize(self, timeout: float = 3.0) -> Dict[str, Any]:
        res = self.request(
            "initialize",
            {"clientInfo": {"name": "codex-delegate", "version": __version__}},
            timeout=timeout,
        )
        self.notify("initialized")
        return res

    def next_message(self, timeout: float = 0.5) -> Optional[Dict[str, Any]]:
        if self.pending_notifications:
            return self.pending_notifications.pop(0)
        return self._transport.recv_msg(timeout=timeout)


def build_sandbox_policy(
    sandbox: str,
    cwd: str,
    add_dirs: Optional[Sequence[str]] = None,
    target_dir: Optional[str] = None,
) -> Dict[str, Any]:
    if sandbox == "read-only":
        return {"type": "readOnly", "networkAccess": False}
    roots: List[str] = [str(Path(cwd).expanduser().resolve())]
    for d in add_dirs or ():
        p = str(Path(d).expanduser().resolve())
        if p not in roots:
            roots.append(p)
    if target_dir:
        p = str(Path(target_dir).expanduser().resolve())
        if p not in roots:
            roots.append(p)
    return {
        "type": "workspaceWrite",
        "writableRoots": roots,
        "networkAccess": False,
    }


def connect_running_daemon(state: StateStore, timeout: float = 1.5) -> Optional[Tuple[AppServerClient, Dict[str, Any]]]:
    """Attempt to connect and handshake with a running managed `codex app-server` daemon."""
    info = state.get_daemon()
    if not info:
        return None
    url = info.get("url")
    token_file = info.get("token_file")
    token: Optional[str] = None
    if isinstance(token_file, str) and Path(token_file).is_file():
        token = Path(token_file).read_text(encoding="utf-8", errors="replace").strip()
    if not isinstance(url, str):
        return None
    try:
        ws = WebSocketClient.connect(url, bearer_token=token, timeout=timeout)
        client = AppServerClient(WebSocketJsonRpcTransport(ws))
        client.initialize(timeout=timeout)
        return client, info
    except Exception:
        return None


def find_free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_managed_daemon(
    codex_bin: str,
    state: StateStore,
    foreground: bool = False,
) -> Dict[str, Any]:
    existing = connect_running_daemon(state, timeout=1.5)
    if existing is not None:
        client, info = existing
        client.close()
        return {"already_running": True, **info}

    port = find_free_loopback_port()
    url = f"ws://127.0.0.1:{port}"
    token = base64.urlsafe_b64encode(os.urandom(24)).decode("ascii")
    token_file = state.daemon_token_path
    token_file.write_text(token, encoding="utf-8")
    if sys.platform != "win32":
        try:
            os.chmod(token_file, 0o600)
        except OSError:
            pass

    cmd = build_codex_argv(
        codex_bin,
        [
            "app-server",
            "--listen",
            url,
            "--ws-auth",
            "capability-token",
            "--ws-token-file",
            str(token_file),
        ],
    )
    env = build_subprocess_env()

    if foreground:
        proc = subprocess.Popen(
            cmd,
            env=env,
            creationflags=win_no_window_flags(),
            start_new_session=(sys.platform != "win32"),
        )
        info = {
            "pid": proc.pid,
            "port": port,
            "url": url,
            "token_file": str(token_file),
            "started_at": utc_now_iso(),
            "foreground": True,
        }
        state.save_daemon(info)
        print(f"[codex-run] app-server daemon running foreground pid={proc.pid} url={url}", flush=True)
        try:
            proc.wait()
        except KeyboardInterrupt:
            kill_process_tree(proc)
        finally:
            state.clear_daemon()
        return info

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": env,
        "close_fds": True,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = win_detached_flags()
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    info = {
        "pid": proc.pid,
        "port": port,
        "url": url,
        "token_file": str(token_file),
        "started_at": utc_now_iso(),
        "foreground": False,
    }
    state.save_daemon(info)

    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            state.clear_daemon()
            raise RuntimeError(f"codex app-server exited prematurely (code={proc.returncode})")
        connected = connect_running_daemon(state, timeout=1.0)
        if connected is not None:
            client, _ = connected
            client.close()
            return {"already_running": False, **info}
        time.sleep(0.15)

    kill_process_tree(proc)
    state.clear_daemon()
    raise TimeoutError("Timed out waiting for codex app-server daemon to accept WebSocket connections")


# ---------------------------------------------------------------------------
# Backend execution: `codex exec --json`
# ---------------------------------------------------------------------------


def execute_via_exec(
    *,
    codex_bin: str,
    action: str,
    mode: str,
    cwd: str,
    sandbox: str,
    prompt: str,
    model: Optional[str],
    effort: Optional[str],
    schema_path: Optional[Path],
    thread_id: Optional[str],
    add_dirs: Sequence[str],
    target_dir: Optional[str],
    extra_env: Dict[str, str],
    timeout_sec: int,
    idle_timeout_sec: int,
    skip_git_repo_check: bool,
    artifacts: RunArtifacts,
    state: StateStore,
    on_thread_id: Callable[[str], None],
    context_window: Optional[int] = None,
    auto_compact_limit: Optional[int] = None,
) -> RunResult:
    codex_args = build_exec_args(
        action=action,
        cwd=cwd,
        sandbox=sandbox,
        result_path=artifacts.result_md,
        model=model,
        effort=effort,
        schema_path=schema_path,
        thread_id=thread_id,
        add_dirs=add_dirs,
        target_dir=target_dir,
        skip_git_repo_check=skip_git_repo_check,
        context_window=context_window,
        auto_compact_limit=auto_compact_limit,
    )
    argv = build_codex_argv(codex_bin, codex_args)
    env = build_subprocess_env(extra_env=extra_env, target_dir=target_dir)
    resolved_cwd = str(Path(cwd).expanduser().resolve())

    ctx_parts: List[str] = []
    if context_window is not None:
        ctx_parts.append(f"context_window={context_window}")
    if auto_compact_limit is not None:
        ctx_parts.append(f"auto_compact_limit={auto_compact_limit}")
    ctx_suffix = (" " + " ".join(ctx_parts)) if ctx_parts else ""
    artifacts.log_progress(
        f"launch backend=exec action={action} mode={mode} sandbox={sandbox} "
        f"model={model or '<config-default>'} effort={effort or '<config-default>'}{ctx_suffix} cwd={resolved_cwd}"
    )

    popen_kwargs: Dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "cwd": resolved_cwd,
        "env": env,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = win_no_window_flags()
    else:
        popen_kwargs["start_new_session"] = True

    start_mono = time.monotonic()
    last_activity = start_mono
    proc = subprocess.Popen(argv, **popen_kwargs)

    # Feed prompt via stdin on a daemon thread so large prompts never deadlock pipe buffers.
    def _write_stdin() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write(prompt)
            if not prompt.endswith("\n"):
                proc.stdin.write("\n")
            proc.stdin.flush()
        except Exception:
            pass
        finally:
            try:
                proc.stdin.close()
            except Exception:
                pass

    t_stdin = threading.Thread(target=_write_stdin, daemon=True)
    t_stdin.start()

    ev_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()

    def _pump_stdout() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                ev_queue.put(("stdout", line))
        finally:
            ev_queue.put(("stdout_eof", None))

    def _pump_stderr() -> None:
        assert proc.stderr is not None
        try:
            for line in proc.stderr:
                ev_queue.put(("stderr", line))
        finally:
            ev_queue.put(("stderr_eof", None))

    t_out = threading.Thread(target=_pump_stdout, daemon=True)
    t_err = threading.Thread(target=_pump_stderr, daemon=True)
    t_out.start()
    t_err.start()

    observed_thread_id: Optional[str] = thread_id if action == "resume" else None
    observed_turn_id: Optional[str] = None
    announced_thread = False
    if observed_thread_id:
        announced_thread = True
        on_thread_id(observed_thread_id)
        state.upsert_thread(
            observed_thread_id,
            {
                "mode": mode,
                "sandbox": sandbox,
                "cwd": resolved_cwd,
                "model": model,
                "effort": effort,
                "context_window": context_window,
                "auto_compact_limit": auto_compact_limit,
                "backend": "exec",
                "last_artifact_dir": str(artifacts.root),
            },
        )

    tokens = TokenStats()
    last_agent_message = ""
    error_message: Optional[str] = None
    commands_run = 0
    files_changed = 0
    stdout_eof = False
    stderr_eof = False
    status = "completed"
    exit_code = EXIT_OK

    try:
        while not (stdout_eof and stderr_eof):
            now = time.monotonic()
            if timeout_sec > 0 and (now - start_mono) >= timeout_sec:
                status = "timeout_wall"
                exit_code = EXIT_TIMEOUT_WALL
                error_message = f"Wall-clock timeout reached ({timeout_sec}s)"
                artifacts.log_progress(f"TIMEOUT: {error_message}; terminating process tree")
                kill_process_tree(proc)
                break
            if idle_timeout_sec > 0 and (now - last_activity) >= idle_timeout_sec:
                status = "timeout_idle"
                exit_code = EXIT_TIMEOUT_IDLE
                error_message = f"Idle watchdog timeout reached ({idle_timeout_sec}s without output)"
                artifacts.log_progress(f"TIMEOUT: {error_message}; terminating process tree")
                kill_process_tree(proc)
                break

            try:
                kind, payload = ev_queue.get(timeout=0.5)
            except queue.Empty:
                if proc.poll() is not None and stdout_eof and stderr_eof:
                    break
                continue

            if kind == "stdout_eof":
                stdout_eof = True
                continue
            if kind == "stderr_eof":
                stderr_eof = True
                continue

            last_activity = time.monotonic()

            if kind == "stderr":
                artifacts.append_stderr(str(payload))
                continue

            parsed = parse_exec_event(str(payload))
            if parsed is None:
                continue

            if parsed.thread_id and not announced_thread:
                observed_thread_id = parsed.thread_id
                announced_thread = True
                on_thread_id(observed_thread_id)
                state.upsert_thread(
                    observed_thread_id,
                    {
                        "mode": mode,
                        "sandbox": sandbox,
                        "cwd": resolved_cwd,
                        "model": model,
                        "effort": effort,
                        "context_window": context_window,
                        "auto_compact_limit": auto_compact_limit,
                        "backend": "exec",
                        "last_artifact_dir": str(artifacts.root),
                    },
                )
            elif parsed.thread_id and not observed_thread_id:
                observed_thread_id = parsed.thread_id

            if parsed.turn_id:
                observed_turn_id = parsed.turn_id
            if parsed.command_completed:
                commands_run += 1
            if parsed.files_changed_count:
                files_changed += parsed.files_changed_count
            if parsed.usage:
                tokens.update_from_dict(parsed.usage)
            if parsed.text:
                last_agent_message = parsed.text
            if parsed.error:
                error_message = parsed.error
            if parsed.summary:
                if parsed.kind == "turn_completed":
                    artifacts.log_progress(f"turn.completed tokens=[{tokens.format_compact()}]")
                else:
                    artifacts.log_progress(parsed.summary)

    except KeyboardInterrupt:
        status = "interrupted"
        exit_code = EXIT_INTERRUPTED
        error_message = "Interrupted by user (SIGINT)"
        artifacts.log_progress("INTERRUPTED: terminating process tree")
        kill_process_tree(proc)

    if status == "completed":
        try:
            rc = proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            kill_process_tree(proc)
            rc = EXIT_ERROR
        if rc != 0:
            status = "failed"
            exit_code = rc if rc > 0 else EXIT_ERROR
            if not error_message:
                stderr_tail = ""
                if artifacts.stderr_log.is_file():
                    stderr_lines = artifacts.stderr_log.read_text(encoding="utf-8", errors="replace").splitlines()
                    stderr_tail = " | ".join(stderr_lines[-5:])
                error_message = f"codex exited with code {rc}" + (f": {stderr_tail}" if stderr_tail else "")

    for t in (t_stdin, t_out, t_err):
        t.join(timeout=1.5)
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass

    # Clear non-fatal warnings from error_message when the run completed cleanly.
    if status == "completed" and exit_code == EXIT_OK:
        error_message = None

    # Ensure result.md is populated even if `-o` did not write (e.g. partial output or version quirk).
    existing_result = artifacts.read_result().strip()
    if not existing_result and last_agent_message.strip():
        artifacts.write_result(last_agent_message.strip() + "\n")
    elif not existing_result and error_message:
        artifacts.write_result(f"# Run Did Not Complete\n\n- Status: `{status}`\n- Error: {error_message}\n")

    elapsed = time.monotonic() - start_mono
    artifacts.log_progress(
        f"finish status={status} exit_code={exit_code} elapsed={elapsed:.1f}s "
        f"cmds={commands_run} files={files_changed} tokens=[{tokens.format_compact()}]"
    )
    if observed_thread_id:
        state.upsert_thread(
            observed_thread_id,
            {
                "mode": mode,
                "sandbox": sandbox,
                "cwd": resolved_cwd,
                "model": model,
                "effort": effort,
                "context_window": context_window,
                "auto_compact_limit": auto_compact_limit,
                "backend": "exec",
                "active_turn_id": None,
                "last_status": status,
                "last_artifact_dir": str(artifacts.root),
            },
        )

    return RunResult(
        status=status,
        exit_code=exit_code,
        backend="exec",
        mode=mode,
        sandbox=sandbox,
        cwd=resolved_cwd,
        model=model,
        effort=effort,
        thread_id=observed_thread_id,
        turn_id=observed_turn_id,
        elapsed_sec=elapsed,
        tokens=tokens,
        artifacts=artifacts,
        error_message=error_message,
        commands_run=commands_run,
        files_changed=files_changed,
        schema_path=str(schema_path) if schema_path else None,
        context_window=context_window,
        auto_compact_limit=auto_compact_limit,
    )


# ---------------------------------------------------------------------------
# Backend execution: `codex app-server` (persistent daemon or stdio v2)
# ---------------------------------------------------------------------------


def execute_via_app_server(
    *,
    client: AppServerClient,
    backend_label: str,
    action: str,
    mode: str,
    cwd: str,
    sandbox: str,
    prompt: str,
    model: Optional[str],
    effort: Optional[str],
    schema_path: Optional[Path],
    thread_id: Optional[str],
    add_dirs: Sequence[str],
    target_dir: Optional[str],
    timeout_sec: int,
    idle_timeout_sec: int,
    artifacts: RunArtifacts,
    state: StateStore,
    on_thread_id: Callable[[str], None],
    context_window: Optional[int] = None,
    auto_compact_limit: Optional[int] = None,
) -> RunResult:
    resolved_cwd = str(Path(cwd).expanduser().resolve())
    ctx_parts: List[str] = []
    if context_window is not None:
        ctx_parts.append(f"context_window={context_window}")
    if auto_compact_limit is not None:
        ctx_parts.append(f"auto_compact_limit={auto_compact_limit}")
    ctx_suffix = (" " + " ".join(ctx_parts)) if ctx_parts else ""
    artifacts.log_progress(
        f"launch backend={backend_label} action={action} mode={mode} sandbox={sandbox} "
        f"model={model or '<config-default>'} effort={effort or '<config-default>'}{ctx_suffix} cwd={resolved_cwd}"
    )

    start_mono = time.monotonic()
    last_activity = start_mono
    observed_thread_id: Optional[str] = None
    observed_turn_id: Optional[str] = None
    tokens = TokenStats()
    commands_run = 0
    files_changed = 0
    delta_chunks: List[str] = []
    final_agent_text = ""
    error_message: Optional[str] = None
    status = "completed"
    exit_code = EXIT_OK

    try:
        common_thread_params: Dict[str, Any] = {
            "cwd": resolved_cwd,
            "sandbox": sandbox,
            "approvalPolicy": "never",
            "ephemeral": False,
        }
        if model:
            common_thread_params["model"] = model
        thread_config: Dict[str, Any] = {}
        if context_window is not None:
            thread_config["model_context_window"] = context_window
        if auto_compact_limit is not None:
            thread_config["model_auto_compact_token_limit"] = auto_compact_limit
        if thread_config:
            common_thread_params["config"] = thread_config

        if action == "run":
            resp = client.request("thread/start", common_thread_params, timeout=20.0)
        elif action == "resume":
            assert thread_id is not None
            resume_params = dict(common_thread_params)
            resume_params.pop("ephemeral", None)
            resume_params["threadId"] = thread_id
            resp = client.request("thread/resume", resume_params, timeout=20.0)
        elif action == "fork":
            assert thread_id is not None
            fork_params = dict(common_thread_params)
            fork_params["threadId"] = thread_id
            resp = client.request("thread/fork", fork_params, timeout=20.0)
        else:
            raise ValueError(f"Unsupported action: {action}")

        thread_obj = resp.get("thread") if isinstance(resp.get("thread"), dict) else {}
        observed_thread_id = str(thread_obj.get("id") or thread_id or "")
        if not observed_thread_id:
            raise RuntimeError("app-server did not return a thread.id")

        on_thread_id(observed_thread_id)
        artifacts.log_progress(f"thread.ready thread_id={observed_thread_id}")

        turn_params: Dict[str, Any] = {
            "threadId": observed_thread_id,
            "input": [{"type": "text", "text": prompt}],
            "cwd": resolved_cwd,
            "approvalPolicy": "never",
            "sandboxPolicy": build_sandbox_policy(
                sandbox=sandbox,
                cwd=resolved_cwd,
                add_dirs=add_dirs,
                target_dir=target_dir,
            ),
        }
        if model:
            turn_params["model"] = model
        if effort:
            turn_params["effort"] = effort
        if schema_path:
            turn_params["outputSchema"] = json.loads(schema_path.read_text(encoding="utf-8"))

        turn_resp = client.request("turn/start", turn_params, timeout=20.0)
        turn_obj = turn_resp.get("turn") if isinstance(turn_resp.get("turn"), dict) else {}
        observed_turn_id = str(turn_obj.get("id") or "") or None
        last_activity = time.monotonic()

        state.upsert_thread(
            observed_thread_id,
            {
                "mode": mode,
                "sandbox": sandbox,
                "cwd": resolved_cwd,
                "model": model,
                "effort": effort,
                "context_window": context_window,
                "auto_compact_limit": auto_compact_limit,
                "backend": backend_label,
                "active_turn_id": observed_turn_id,
                "last_artifact_dir": str(artifacts.root),
            },
        )
        artifacts.log_progress(f"turn.started turn_id={observed_turn_id or 'unknown'}")

        while True:
            now = time.monotonic()
            if timeout_sec > 0 and (now - start_mono) >= timeout_sec:
                status = "timeout_wall"
                exit_code = EXIT_TIMEOUT_WALL
                error_message = f"Wall-clock timeout reached ({timeout_sec}s)"
                artifacts.log_progress(f"TIMEOUT: {error_message}; interrupting turn")
                if observed_turn_id:
                    try:
                        client.request(
                            "turn/interrupt",
                            {"threadId": observed_thread_id, "turnId": observed_turn_id},
                            timeout=5.0,
                        )
                    except Exception:
                        pass
                break

            if idle_timeout_sec > 0 and (now - last_activity) >= idle_timeout_sec:
                status = "timeout_idle"
                exit_code = EXIT_TIMEOUT_IDLE
                error_message = f"Idle watchdog timeout reached ({idle_timeout_sec}s without output)"
                artifacts.log_progress(f"TIMEOUT: {error_message}; interrupting turn")
                if observed_turn_id:
                    try:
                        client.request(
                            "turn/interrupt",
                            {"threadId": observed_thread_id, "turnId": observed_turn_id},
                            timeout=5.0,
                        )
                    except Exception:
                        pass
                break

            try:
                msg = client.next_message(timeout=0.5)
            except EOFError as exc:
                status = "failed"
                exit_code = EXIT_ERROR
                error_message = f"app-server connection closed mid-turn: {exc}"
                artifacts.log_progress(f"ERROR: {error_message}")
                break

            if msg is None:
                continue

            last_activity = time.monotonic()
            # Defensively reply to unexpected server-initiated RPC requests so the turn never deadlocks.
            if "id" in msg and "method" in msg:
                try:
                    client._transport.send_msg(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {
                                "code": -32601,
                                "message": f"Non-interactive codex-delegate declined server request: {msg.get('method')}",
                            },
                        }
                    )
                except Exception:
                    pass
                artifacts.log_progress(f"declined unexpected server request: {msg.get('method')}")
                continue

            method = str(msg.get("method") or "")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

            # Filter notifications to our thread if threadId is present.
            msg_tid = params.get("threadId")
            if msg_tid and observed_thread_id and str(msg_tid) != observed_thread_id:
                continue

            if method == "item/agentMessage/delta":
                delta = params.get("delta")
                if isinstance(delta, str):
                    delta_chunks.append(delta)
            elif method == "item/started":
                item = params.get("item") if isinstance(params.get("item"), dict) else {}
                itype = str(item.get("type") or "")
                if itype == "commandExecution":
                    artifacts.log_progress(f"cmd start: {_truncate_oneline(str(item.get('command') or ''), 140)}")
                elif itype == "fileChange":
                    artifacts.log_progress("file_change start")
            elif method == "item/completed":
                item = params.get("item") if isinstance(params.get("item"), dict) else {}
                itype = str(item.get("type") or "")
                if itype == "agentMessage":
                    txt = _extract_text_from_item(item)
                    if txt:
                        final_agent_text = txt
                        artifacts.log_progress(f"agent_message completed ({len(txt)} chars)")
                elif itype == "commandExecution":
                    commands_run += 1
                    ec = item.get("exitCode")
                    cmd = _truncate_oneline(str(item.get("command") or ""), 140)
                    artifacts.log_progress(f"cmd done ({item.get('status')}, exit={ec}): {cmd}")
                elif itype == "fileChange":
                    changes = item.get("changes") if isinstance(item.get("changes"), list) else []
                    files_changed += len(changes) or 1
                    artifacts.log_progress(f"file_change done ({len(changes)} files)")
                elif itype == "reasoning":
                    summary_parts = item.get("summary")
                    if isinstance(summary_parts, list) and summary_parts:
                        artifacts.log_progress(f"reasoning: {_truncate_oneline(' '.join(str(x) for x in summary_parts), 140)}")
            elif method == "thread/tokenUsage/updated":
                tu = params.get("tokenUsage") if isinstance(params.get("tokenUsage"), dict) else {}
                total = tu.get("total") if isinstance(tu.get("total"), dict) else tu.get("last")
                if isinstance(total, dict):
                    tokens.update_from_dict(total)
            elif method == "error":
                err = params.get("error")
                error_message = err.get("message") if isinstance(err, dict) else str(params.get("message") or err)
                artifacts.log_progress(f"error: {error_message}")
            elif method == "turn/completed":
                t_obj = params.get("turn") if isinstance(params.get("turn"), dict) else {}
                t_status = str(t_obj.get("status") or "completed")
                # Check if turn.items holds final agentMessage text
                for it in t_obj.get("items") or []:
                    if isinstance(it, dict) and it.get("type") == "agentMessage":
                        txt = _extract_text_from_item(it)
                        if txt:
                            final_agent_text = txt
                if t_status == "failed":
                    status = "failed"
                    exit_code = EXIT_ERROR
                    t_err = t_obj.get("error")
                    if isinstance(t_err, dict) and t_err.get("message"):
                        error_message = str(t_err["message"])
                    elif not error_message:
                        error_message = "turn failed"
                elif t_status == "interrupted":
                    status = "interrupted"
                    exit_code = EXIT_INTERRUPTED
                    error_message = error_message or "turn interrupted"
                artifacts.log_progress(f"turn.completed status={t_status} tokens=[{tokens.format_compact()}]")
                break

    except KeyboardInterrupt:
        status = "interrupted"
        exit_code = EXIT_INTERRUPTED
        error_message = "Interrupted by user (SIGINT)"
        if observed_thread_id and observed_turn_id:
            try:
                client.request(
                    "turn/interrupt",
                    {"threadId": observed_thread_id, "turnId": observed_turn_id},
                    timeout=3.0,
                )
            except Exception:
                pass
    except Exception as exc:
        status = "failed"
        exit_code = EXIT_ERROR
        error_message = str(exc)
        artifacts.log_progress(f"ERROR: {error_message}")
    finally:
        client.close()

    text_out = final_agent_text.strip() or "".join(delta_chunks).strip()
    if text_out:
        artifacts.write_result(text_out + "\n")
    elif error_message:
        artifacts.write_result(f"# Run Did Not Complete\n\n- Status: `{status}`\n- Error: {error_message}\n")

    elapsed = time.monotonic() - start_mono
    artifacts.log_progress(
        f"finish status={status} exit_code={exit_code} elapsed={elapsed:.1f}s "
        f"cmds={commands_run} files={files_changed} tokens=[{tokens.format_compact()}]"
    )
    if observed_thread_id:
        state.upsert_thread(
            observed_thread_id,
            {
                "mode": mode,
                "sandbox": sandbox,
                "cwd": resolved_cwd,
                "model": model,
                "effort": effort,
                "context_window": context_window,
                "auto_compact_limit": auto_compact_limit,
                "backend": backend_label,
                "active_turn_id": None,
                "last_status": status,
                "last_artifact_dir": str(artifacts.root),
            },
        )

    return RunResult(
        status=status,
        exit_code=exit_code,
        backend=backend_label,
        mode=mode,
        sandbox=sandbox,
        cwd=resolved_cwd,
        model=model,
        effort=effort,
        thread_id=observed_thread_id,
        turn_id=observed_turn_id,
        elapsed_sec=elapsed,
        tokens=tokens,
        artifacts=artifacts,
        error_message=error_message,
        commands_run=commands_run,
        files_changed=files_changed,
        schema_path=str(schema_path) if schema_path else None,
        context_window=context_window,
        auto_compact_limit=auto_compact_limit,
    )


# ---------------------------------------------------------------------------
# Prompt loading & compact output presentation
# ---------------------------------------------------------------------------


def read_prompt(prompt: Optional[str], prompt_file: Optional[str], stdin_stream: Any = None) -> str:
    if prompt is not None and prompt_file is not None:
        raise ValueError("Provide either --prompt or --prompt-file, not both.")
    if prompt is not None:
        text = prompt
    elif prompt_file is not None and prompt_file != "-":
        p = Path(prompt_file).expanduser()
        if not p.is_file():
            raise FileNotFoundError(f"Prompt file not found: {p}")
        text = p.read_text(encoding="utf-8")
    else:
        stream = sys.stdin if stdin_stream is None else stdin_stream
        if hasattr(stream, "isatty") and stream.isatty():
            raise ValueError("No prompt supplied. Use --prompt, --prompt-file, or pipe via stdin.")
        text = stream.read()
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Prompt is empty.")
    return text


def format_result_preview(text: str) -> Tuple[str, bool]:
    stripped = text.strip()
    if not stripped:
        return "(empty result)", False
    lines = stripped.splitlines()
    truncated = False
    if len(lines) > MAX_STDOUT_PREVIEW_LINES:
        lines = lines[:MAX_STDOUT_PREVIEW_LINES]
        truncated = True
    preview = "\n".join(lines)
    if len(preview) > MAX_STDOUT_PREVIEW_CHARS:
        preview = preview[:MAX_STDOUT_PREVIEW_CHARS].rstrip()
        truncated = True
    return preview, truncated


def print_compact_summary(result: RunResult, json_summary: bool = False) -> None:
    summary = result.to_summary_dict()
    result.artifacts.write_meta(summary)

    if json_summary:
        print(json.dumps(summary, indent=2, ensure_ascii=False), flush=True)
        return

    print("", flush=True)
    print("=== codex-run summary ===", flush=True)
    print(
        f"status={result.status} exit_code={result.exit_code} backend={result.backend} "
        f"mode={result.mode} sandbox={result.sandbox} elapsed={result.elapsed_sec:.1f}s",
        flush=True,
    )
    print(
        f"thread_id={result.thread_id or 'n/a'} model={result.model or '<default>'} "
        f"effort={result.effort or '<default>'} cmds={result.commands_run} files={result.files_changed}",
        flush=True,
    )
    if result.context_window is not None or result.auto_compact_limit is not None:
        print(
            f"context: context_window={result.context_window or '<default>'} "
            f"auto_compact_limit={result.auto_compact_limit or '<default>'}",
            flush=True,
        )
    print(f"tokens: {result.tokens.format_compact()}", flush=True)
    print(f"progress_log: {result.artifacts.progress_log}", flush=True)
    print(f"result_md:    {result.artifacts.result_md}", flush=True)
    if result.error_message:
        print(f"error:        {result.error_message}", flush=True)
    if result.thread_id:
        print(
            "resume_cmd:   "
            + format_resume_command(
                result.thread_id,
                result.cwd,
                result.mode,
                context_window=result.context_window,
                auto_compact_limit=result.auto_compact_limit,
            ),
            flush=True,
        )

    preview, truncated = format_result_preview(result.artifacts.read_result())
    print("--- result preview ---", flush=True)
    print(preview, flush=True)
    if truncated:
        print(f"... [truncated; read full output at {result.artifacts.result_md}]", flush=True)


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------


def resolve_execution_parameters(
    *,
    action: str,
    mode: Optional[str],
    sandbox: Optional[str],
    thread_id: Optional[str],
    output_schema: Optional[str],
    no_default_schema: bool,
    timeout: Optional[int],
    idle_timeout: Optional[int],
    state: StateStore,
) -> Tuple[str, str, Optional[Path], int, int]:
    """Resolve effective (mode, sandbox, schema_path, timeout_sec, idle_timeout_sec)."""
    if action == "run":
        assert mode is not None
        spec = MODE_SPECS[mode]
        eff_mode = spec.name
        eff_sandbox = sandbox or spec.sandbox
        eff_timeout = timeout if timeout is not None else spec.timeout_sec
        eff_idle = idle_timeout if idle_timeout is not None else spec.idle_timeout_sec
        if output_schema:
            eff_schema: Optional[Path] = Path(output_schema).expanduser().resolve()
        elif not no_default_schema and spec.default_schema and spec.default_schema.is_file():
            eff_schema = spec.default_schema
        else:
            eff_schema = None
        return eff_mode, eff_sandbox, eff_schema, eff_timeout, eff_idle

    # resume / fork
    saved = state.get_thread(thread_id) if thread_id else None
    eff_mode = mode or (saved.get("mode") if saved and saved.get("mode") in MODE_SPECS else "review")
    if sandbox:
        eff_sandbox = sandbox
    elif mode and mode in MODE_SPECS:
        eff_sandbox = MODE_SPECS[mode].sandbox
    elif saved and saved.get("sandbox") in SUPPORTED_SANDBOXES:
        eff_sandbox = str(saved["sandbox"])
    else:
        # Strict least-privilege fallback when resuming an untracked thread without --mode/--sandbox.
        eff_sandbox = "read-only"

    eff_timeout = timeout if timeout is not None else RESUME_DEFAULT_TIMEOUT_SEC
    eff_idle = idle_timeout if idle_timeout is not None else RESUME_DEFAULT_IDLE_TIMEOUT_SEC
    eff_schema = Path(output_schema).expanduser().resolve() if output_schema else None
    return eff_mode, eff_sandbox, eff_schema, eff_timeout, eff_idle


def handle_execute(args: argparse.Namespace, action: str) -> int:
    codex_bin = resolve_codex_binary()
    if not codex_bin:
        print("[codex-run] ERROR: `codex` CLI not found in PATH or standard install directories.", file=sys.stderr)
        return EXIT_USAGE

    cwd_path = Path(args.cwd).expanduser()
    if not cwd_path.is_dir():
        print(f"[codex-run] ERROR: --cwd directory does not exist: {cwd_path}", file=sys.stderr)
        return EXIT_USAGE
    resolved_cwd = str(cwd_path.resolve())

    try:
        prompt = read_prompt(args.prompt, args.prompt_file)
        extra_env = parse_env_overrides(args.env)
        eff_context_window, eff_auto_compact_limit = resolve_context_limits(
            args.context_window, args.auto_compact_limit
        )
    except (ValueError, FileNotFoundError) as exc:
        print(f"[codex-run] ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE

    state = StateStore()
    config = load_codex_config()
    eff_model, eff_effort = resolve_model_and_effort(args.model, args.effort, config)
    thread_id = getattr(args, "thread_id", None)

    eff_mode, eff_sandbox, eff_schema, eff_timeout, eff_idle = resolve_execution_parameters(
        action=action,
        mode=getattr(args, "mode", None),
        sandbox=getattr(args, "sandbox", None),
        thread_id=thread_id,
        output_schema=args.output_schema,
        no_default_schema=getattr(args, "no_default_schema", False),
        timeout=args.timeout,
        idle_timeout=args.idle_timeout,
        state=state,
    )

    if eff_schema is not None and not eff_schema.is_file():
        print(f"[codex-run] ERROR: --output-schema file not found: {eff_schema}", file=sys.stderr)
        return EXIT_USAGE

    target_dir = args.target_dir
    if target_dir and eff_sandbox == "workspace-write":
        Path(target_dir).expanduser().mkdir(parents=True, exist_ok=True)

    artifacts = RunArtifacts(mode=f"{action}-{eff_mode}" if action != "run" else eff_mode, artifact_dir=args.artifact_dir)

    for warn in check_context_limit_warnings(eff_model, eff_context_window, eff_auto_compact_limit, config):
        artifacts.log_progress(f"WARNING: {warn}")
        print(f"[codex-run] WARNING: {warn}", file=sys.stderr, flush=True)

    # First-line immediate announcement before launching Codex.
    if not args.json_summary:
        print(
            f"[codex-run] artifact_dir={artifacts.root} progress_log={artifacts.progress_log} result_md={artifacts.result_md}",
            flush=True,
        )

    def _announce_thread(tid: str) -> None:
        if not args.json_summary:
            ctx_bits: List[str] = []
            if eff_context_window is not None:
                ctx_bits.append(f"context_window={eff_context_window}")
            if eff_auto_compact_limit is not None:
                ctx_bits.append(f"auto_compact_limit={eff_auto_compact_limit}")
            ctx_info = (" " + " ".join(ctx_bits)) if ctx_bits else ""
            print(
                f"[codex-run] thread_id={tid} mode={eff_mode} sandbox={eff_sandbox} "
                f"model={eff_model or '<default>'} effort={eff_effort or '<default>'}{ctx_info}",
                flush=True,
            )
            print(
                "[codex-run] resume_hint: "
                + format_resume_command(
                    tid,
                    resolved_cwd,
                    eff_mode,
                    context_window=eff_context_window,
                    auto_compact_limit=eff_auto_compact_limit,
                ),
                flush=True,
            )

    backend_choice = args.backend
    needs_subprocess_env = bool(extra_env or target_dir)

    selected_client: Optional[AppServerClient] = None
    backend_label = "exec"

    if backend_choice == "auto":
        if not needs_subprocess_env:
            connected = connect_running_daemon(state, timeout=1.5)
            if connected is not None:
                selected_client, _ = connected
                backend_label = "app-server-daemon"
    elif backend_choice == "app-server":
        connected = connect_running_daemon(state, timeout=1.5)
        if connected is not None:
            selected_client, _ = connected
            backend_label = "app-server-daemon"
        else:
            # In-process stdio app-server transport (still persistent thread on disk).
            cmd = build_codex_argv(codex_bin, ["app-server", "--stdio"])
            env = build_subprocess_env(extra_env=extra_env, target_dir=target_dir)
            popen_kwargs: Dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "cwd": resolved_cwd,
                "env": env,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
            }
            if sys.platform == "win32":
                popen_kwargs["creationflags"] = win_no_window_flags()
            else:
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **popen_kwargs)
            client = AppServerClient(StdioJsonRpcTransport(proc, artifacts=artifacts))
            try:
                client.initialize(timeout=8.0)
                selected_client = client
                backend_label = "app-server-stdio"
            except Exception as exc:
                client.close()
                artifacts.log_progress(f"app-server stdio handshake failed ({exc}); falling back to exec")
                selected_client = None

    if selected_client is not None:
        result = execute_via_app_server(
            client=selected_client,
            backend_label=backend_label,
            action=action,
            mode=eff_mode,
            cwd=resolved_cwd,
            sandbox=eff_sandbox,
            prompt=prompt,
            model=eff_model,
            effort=eff_effort,
            schema_path=eff_schema,
            thread_id=thread_id,
            add_dirs=args.add_dir or (),
            target_dir=target_dir,
            timeout_sec=eff_timeout,
            idle_timeout_sec=eff_idle,
            artifacts=artifacts,
            state=state,
            on_thread_id=_announce_thread,
            context_window=eff_context_window,
            auto_compact_limit=eff_auto_compact_limit,
        )
    else:
        result = execute_via_exec(
            codex_bin=codex_bin,
            action=action,
            mode=eff_mode,
            cwd=resolved_cwd,
            sandbox=eff_sandbox,
            prompt=prompt,
            model=eff_model,
            effort=eff_effort,
            schema_path=eff_schema,
            thread_id=thread_id,
            add_dirs=args.add_dir or (),
            target_dir=target_dir,
            extra_env=extra_env,
            timeout_sec=eff_timeout,
            idle_timeout_sec=eff_idle,
            skip_git_repo_check=not args.no_skip_git_repo_check,
            artifacts=artifacts,
            state=state,
            on_thread_id=_announce_thread,
            context_window=eff_context_window,
            auto_compact_limit=eff_auto_compact_limit,
        )

    print_compact_summary(result, json_summary=args.json_summary)
    return result.exit_code


def handle_steer(args: argparse.Namespace) -> int:
    try:
        prompt = read_prompt(args.prompt, args.prompt_file)
    except (ValueError, FileNotFoundError) as exc:
        print(f"[codex-run] ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE

    state = StateStore()
    connected = connect_running_daemon(state, timeout=2.0)
    if connected is None:
        print(
            "[codex-run] ERROR: No running managed `codex app-server` daemon found. "
            "Start one via `codex_run.py daemon run` (or `daemon start`) to use mid-turn `steer`, "
            "or use `codex_run.py resume <thread_id>` after the turn finishes.",
            file=sys.stderr,
        )
        return EXIT_ERROR

    client, _ = connected
    try:
        turn_id = args.turn_id
        if not turn_id:
            rec = state.get_thread(args.thread_id)
            if rec and rec.get("active_turn_id"):
                turn_id = str(rec["active_turn_id"])
        if not turn_id:
            print(
                f"[codex-run] ERROR: No active turn_id recorded for thread {args.thread_id}. "
                "Pass --turn-id explicitly or use `resume`.",
                file=sys.stderr,
            )
            return EXIT_ERROR

        resp = client.request(
            "turn/steer",
            {
                "threadId": args.thread_id,
                "expectedTurnId": turn_id,
                "input": [{"type": "text", "text": prompt}],
            },
            timeout=10.0,
        )
        print(json.dumps({"status": "steered", "thread_id": args.thread_id, **resp}, ensure_ascii=False))
        return EXIT_OK
    except Exception as exc:
        print(f"[codex-run] ERROR: turn/steer failed: {exc}", file=sys.stderr)
        return EXIT_ERROR
    finally:
        client.close()


def handle_daemon(args: argparse.Namespace) -> int:
    state = StateStore()
    action = args.daemon_action

    if action == "status":
        connected = connect_running_daemon(state, timeout=1.5)
        if connected is not None:
            client, info = connected
            client.close()
            out = {"status": "running", "pid": info.get("pid"), "url": info.get("url"), "started_at": info.get("started_at")}
        else:
            out = {"status": "stopped", "fallback_backend": "exec"}
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return EXIT_OK

    if action == "stop":
        info = state.get_daemon()
        if info and isinstance(info.get("pid"), int):
            kill_pid_tree(info["pid"])
            state.clear_daemon()
            print(f"[codex-run] stopped app-server daemon pid={info['pid']}")
        else:
            state.clear_daemon()
            print("[codex-run] no managed app-server daemon running")
        return EXIT_OK

    codex_bin = resolve_codex_binary()
    if not codex_bin:
        print("[codex-run] ERROR: `codex` CLI not found.", file=sys.stderr)
        return EXIT_USAGE

    try:
        info = start_managed_daemon(codex_bin, state, foreground=(action == "run"))
        if action == "start":
            print(json.dumps({"status": "running", "pid": info.get("pid"), "url": info.get("url"), "already_running": info.get("already_running", False)}, indent=2))
        return EXIT_OK
    except Exception as exc:
        print(f"[codex-run] ERROR: failed to start app-server daemon: {exc}", file=sys.stderr)
        return EXIT_ERROR


def probe_official_model_list(
    codex_bin: str,
    *,
    include_hidden: bool = False,
    timeout: float = 5.0,
) -> List[Dict[str, Any]]:
    """Query Codex CLI's embedded official OpenAI model catalog via an isolated CODEX_HOME (zero network)."""
    cmd = build_codex_argv(codex_bin, ["app-server", "-c", 'model_provider="openai"', "--stdio"])
    with tempfile.TemporaryDirectory(prefix="codex-official-catalog-") as tmp_home:
        env = build_subprocess_env(extra_env={"CODEX_HOME": tmp_home})
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "env": env,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = win_no_window_flags()
        else:
            popen_kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception:
            return []
        client = AppServerClient(StdioJsonRpcTransport(proc))
        try:
            client.initialize(timeout=min(3.0, timeout))
            res = client.request("model/list", {"includeHidden": include_hidden}, timeout=timeout)
            raw = res.get("data") or res.get("models") or []
            return _extract_model_details(raw) if isinstance(raw, list) else []
        except Exception:
            return []
        finally:
            client.close()


def _enrich_model_context_from_cache(
    model_details: List[Dict[str, Any]],
    cached_details: Sequence[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    by_slug = {
        str(item["slug"]): item
        for item in cached_details
        if isinstance(item, dict) and isinstance(item.get("slug"), str)
    }
    enriched: List[Dict[str, Any]] = []
    for entry in model_details:
        merged = dict(entry)
        cached = by_slug.get(str(merged.get("slug") or ""))
        if cached:
            for field_name in ("context_window", "max_context_window", "effective_context_window_percent"):
                if merged.get(field_name) is None and cached.get(field_name) is not None:
                    merged[field_name] = cached[field_name]
        enriched.append(merged)
    return enriched


def handle_models(args: argparse.Namespace) -> int:
    codex_bin = resolve_codex_binary()
    probe = probe_codex_cli(codex_bin)
    config = load_codex_config()
    eff_model, eff_effort = resolve_model_and_effort(None, None, config)
    try:
        env_ctx_window, env_compact_limit = resolve_context_limits(None, None)
    except ValueError:
        env_ctx_window, env_compact_limit = None, None
    eff_ctx_window = env_ctx_window if env_ctx_window is not None else config.get("model_context_window")
    eff_compact_limit = (
        env_compact_limit if env_compact_limit is not None else config.get("model_auto_compact_token_limit")
    )

    source_req = getattr(args, "source", "official")
    include_hidden = bool(getattr(args, "include_hidden", False))
    catalog_source = source_req
    model_details: List[Dict[str, Any]] = []
    cached_details = list(config.get("cached_model_details") or [])

    if source_req == "official":
        if codex_bin and probe.get("supports_app_server"):
            model_details = probe_official_model_list(codex_bin, include_hidden=include_hidden)
        if model_details:
            model_details = _enrich_model_context_from_cache(model_details, cached_details)
        else:
            model_details = cached_details
            catalog_source = "cache (fallback)" if model_details else "unavailable"
    else:
        model_details = cached_details
        catalog_source = "cache"

    model_slugs = [m["slug"] for m in model_details]

    payload = {
        "codex_binary": probe["path"],
        "codex_version": probe["version"],
        "resolved_default_model": eff_model,
        "resolved_default_effort": eff_effort,
        "resolved_default_context_window": eff_ctx_window,
        "resolved_default_auto_compact_limit": eff_compact_limit,
        "model_provider": config.get("model_provider"),
        "provider_name": config.get("provider_name"),
        "provider_wire_api": config.get("provider_wire_api"),
        "provider_requires_openai_auth": config.get("provider_requires_openai_auth"),
        "catalog_source": catalog_source,
        "common_efforts": list(COMMON_EFFORTS),
        "supported_efforts": list(COMMON_EFFORTS),
        "accepts_custom_effort": True,
        "cached_models": model_slugs,
        "cached_model_details": model_details,
        "available_models": model_details,
        "config_path": config.get("config_path"),
    }
    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return EXIT_OK

    print("=== Codex Models & Defaults ===")
    print(f"codex_cli:        {payload['codex_version'] or 'NOT FOUND'} ({payload['codex_binary'] or 'n/a'})")
    print(f"config_path:      {payload['config_path']}")
    print(f"default_model:    {payload['resolved_default_model'] or '<unset>'}")
    print(f"default_effort:   {payload['resolved_default_effort'] or '<unset>'}")
    print(
        f"context_limits:   window={eff_ctx_window or '<model-default>'}, "
        f"auto_compact={eff_compact_limit or '<model-default>'}"
    )
    print(
        f"provider:         {payload['model_provider'] or '<default>'} "
        f"(name={payload['provider_name'] or 'n/a'}, wire={payload['provider_wire_api'] or 'n/a'})"
    )
    print(f"catalog_source:   {catalog_source}")
    print(f"common_efforts:   {', '.join(COMMON_EFFORTS)} (any model-advertised level accepted)")
    if model_details:
        print("available_models:")
        shown = model_details[:30]
        width = max(len(m["slug"]) for m in shown)
        ctx_labels = [
            f"ctx={m.get('context_window') or '-'}/max={m.get('max_context_window') or '-'}"
            if (m.get("context_window") is not None or m.get("max_context_window") is not None)
            else "ctx=-"
            for m in shown
        ]
        ctx_width = max(len(lbl) for lbl in ctx_labels)
        has_any_ctx = any(lbl != "ctx=-" for lbl in ctx_labels)
        for m, ctx_lbl in zip(shown, ctx_labels):
            def_e = m.get("default_effort") or "-"
            effs = ", ".join(m.get("supported_efforts") or []) or "-"
            ctx_col = f"  {ctx_lbl:<{ctx_width}}" if has_any_ctx else ""
            print(f"  - {m['slug']:<{width}}  default={def_e:<8}{ctx_col}  efforts=[{effs}]")
    return EXIT_OK


def handle_status(args: argparse.Namespace) -> int:
    codex_bin = resolve_codex_binary()
    probe = probe_codex_cli(codex_bin)
    config = load_codex_config()
    state = StateStore()
    eff_model, eff_effort = resolve_model_and_effort(None, None, config)
    try:
        env_ctx_window, env_compact_limit = resolve_context_limits(None, None)
    except ValueError:
        env_ctx_window, env_compact_limit = None, None
    eff_ctx_window = env_ctx_window if env_ctx_window is not None else config.get("model_context_window")
    eff_compact_limit = (
        env_compact_limit if env_compact_limit is not None else config.get("model_auto_compact_token_limit")
    )

    daemon_connected = connect_running_daemon(state, timeout=1.0)
    if daemon_connected is not None:
        client, dinfo = daemon_connected
        client.close()
        daemon_status = {"running": True, "pid": dinfo.get("pid"), "url": dinfo.get("url")}
        effective_backend = "app-server-daemon"
    else:
        daemon_status = {"running": False, "pid": None, "url": None}
        effective_backend = "exec"

    modes_table = {
        name: {
            "sandbox": spec.sandbox,
            "timeout_sec": spec.timeout_sec,
            "idle_timeout_sec": spec.idle_timeout_sec,
            "default_schema": str(spec.default_schema) if spec.default_schema else None,
        }
        for name, spec in MODE_SPECS.items()
    }
    payload = {
        "wrapper_version": __version__,
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "codex": probe,
        "resolved_default_model": eff_model,
        "resolved_default_effort": eff_effort,
        "resolved_default_context_window": eff_ctx_window,
        "resolved_default_auto_compact_limit": eff_compact_limit,
        "config_sandbox_mode": config.get("config_sandbox_mode"),
        "effective_auto_backend": effective_backend,
        "managed_daemon": daemon_status,
        "default_audit_schema": str(DEFAULT_AUDIT_SCHEMA),
        "default_audit_schema_exists": DEFAULT_AUDIT_SCHEMA.is_file(),
        "state_dir": str(state.state_dir),
        "modes": modes_table,
        "recent_threads": state.list_threads(limit=5),
    }

    if args.json:
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return EXIT_OK

    print("=== codex-run status ===")
    print(f"wrapper:          v{__version__} (Python {payload['python_version']}, {sys.platform})")
    print(f"codex_cli:        {probe['version'] or 'NOT FOUND'} ({probe['path'] or 'n/a'})")
    print(f"capabilities:     exec_json={probe['supports_exec_json']}, app_server={probe['supports_app_server']}")
    print(f"defaults:         model={eff_model or '<unset>'}, effort={eff_effort or '<unset>'}")
    print(
        f"context_limits:   window={eff_ctx_window or '<model-default>'}, "
        f"auto_compact={eff_compact_limit or '<model-default>'}"
    )
    print(
        f"backend(auto):    {effective_backend} "
        f"(managed_daemon={'running ' + str(daemon_status['url']) if daemon_status['running'] else 'stopped -> fallback exec'})"
    )
    print(f"audit_schema:     {DEFAULT_AUDIT_SCHEMA} (exists={DEFAULT_AUDIT_SCHEMA.is_file()})")
    print(f"state_dir:        {state.state_dir}")
    print("modes:")
    for name, m in modes_table.items():
        schema_tag = " [default-schema]" if m["default_schema"] else ""
        print(
            f"  - {name:12s} sandbox={m['sandbox']:15s} "
            f"timeout={m['timeout_sec']//60:2d}m idle={m['idle_timeout_sec']//60:2d}m{schema_tag}"
        )
    if payload["recent_threads"]:
        print("recent_threads:")
        for rec in payload["recent_threads"]:
            print(
                f"  - {rec['thread_id']} mode={rec.get('mode')} sandbox={rec.get('sandbox')} "
                f"status={rec.get('last_status', 'unknown')} updated={rec.get('updated_at')}"
            )
    return EXIT_OK


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------


def _add_common_exec_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cwd", required=True, help="Target repository or working directory.")
    parser.add_argument("--prompt", default=None, help="Inline prompt text (prefer --prompt-file or stdin for long prompts).")
    parser.add_argument("--prompt-file", default=None, help="UTF-8 file containing the prompt.")
    parser.add_argument("--model", default=None, help="Override Codex model (default: from ~/.codex/config.toml).")
    parser.add_argument(
        "--effort",
        type=validate_effort,
        default=None,
        help="Override reasoning effort (e.g. none|minimal|low|medium|high|xhigh|max|ultra, or any model-advertised level).",
    )
    parser.add_argument(
        "--context-window",
        type=validate_positive_int,
        default=None,
        help=(
            "Optional override for Codex model_context_window (tokens). "
            "Only set after confirming the target model's maximum context window (e.g. via `models`)."
        ),
    )
    parser.add_argument(
        "--auto-compact-limit",
        type=validate_positive_int,
        default=None,
        help=(
            "Optional override for Codex model_auto_compact_token_limit (tokens). "
            "Only set after confirming the target model's maximum context window; keep below effective context window."
        ),
    )
    parser.add_argument("--output-schema", default=None, help="JSON Schema path constraining final response.")
    parser.add_argument(
        "--target-dir",
        default=None,
        help="Isolated build output dir (sets CARGO_TARGET_DIR & CODEX_TARGET_DIR; auto-added as writable dir in workspace-write).",
    )
    parser.add_argument(
        "--add-dir",
        action="append",
        default=[],
        help="Additional writable directory for workspace-write sandbox (repeatable).",
    )
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        help="Extra environment variable KEY=VALUE forwarded to Codex subprocess (repeatable).",
    )
    parser.add_argument("--timeout", type=int, default=None, help="Wall-clock timeout in seconds.")
    parser.add_argument("--idle-timeout", type=int, default=None, help="Idle watchdog timeout in seconds.")
    parser.add_argument("--artifact-dir", default=None, help="Custom directory for progress.log, result.md, meta.json.")
    parser.add_argument(
        "--backend",
        choices=SUPPORTED_BACKENDS,
        default="auto",
        help="Execution backend: auto (reuse running app-server daemon else exec), app-server, or exec.",
    )
    parser.add_argument(
        "--no-skip-git-repo-check",
        action="store_true",
        help="Require target --cwd to be a Git repository.",
    )
    parser.add_argument(
        "--json-summary",
        action="store_true",
        help="Emit final compact summary as JSON on stdout.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex_run.py",
        description="Lightweight cross-platform subagent orchestrator for local Codex CLI.",
    )
    parser.add_argument("--version", action="version", version=f"codex_run.py {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # run
    p_run = sub.add_parser("run", help="Start a new persistent Codex session.")
    p_run.add_argument("--mode", required=True, choices=tuple(MODE_SPECS.keys()), help="Execution mode.")
    p_run.add_argument(
        "--no-default-schema",
        action="store_true",
        help="Disable auto-attaching audit-report.schema.json in audit/plan-review modes.",
    )
    _add_common_exec_args(p_run)

    # resume
    p_resume = sub.add_parser("resume", help="Resume a previous persistent Codex thread.")
    p_resume.add_argument("thread_id", help="Persisted Codex thread/session UUID.")
    p_resume.add_argument(
        "--mode",
        choices=tuple(MODE_SPECS.keys()),
        default=None,
        help="Optional mode override (otherwise inferred from tracked thread state).",
    )
    p_resume.add_argument(
        "--sandbox",
        choices=SUPPORTED_SANDBOXES,
        default=None,
        help="Explicit sandbox override (read-only|workspace-write).",
    )
    _add_common_exec_args(p_resume)

    # fork
    p_fork = sub.add_parser("fork", help="Fork an existing Codex thread into a new session.")
    p_fork.add_argument("thread_id", help="Source Codex thread/session UUID to fork.")
    p_fork.add_argument(
        "--mode",
        choices=tuple(MODE_SPECS.keys()),
        default=None,
        help="Optional mode override.",
    )
    p_fork.add_argument(
        "--sandbox",
        choices=SUPPORTED_SANDBOXES,
        default=None,
        help="Explicit sandbox override (read-only|workspace-write).",
    )
    _add_common_exec_args(p_fork)

    # steer
    p_steer = sub.add_parser("steer", help="Inject live steering input into an active app-server turn.")
    p_steer.add_argument("thread_id", help="Active Codex thread UUID.")
    p_steer.add_argument("--turn-id", default=None, help="Expected active turn ID (auto-detected if tracked).")
    p_steer.add_argument("--prompt", default=None, help="Inline steering prompt.")
    p_steer.add_argument("--prompt-file", default=None, help="UTF-8 file with steering prompt.")

    # daemon
    p_daemon = sub.add_parser("daemon", help="Manage optional persistent local codex app-server daemon.")
    p_daemon.add_argument("daemon_action", choices=("start", "run", "stop", "status"))

    # models
    p_models = sub.add_parser("models", help="Show resolved Codex model, provider, and official reasoning effort catalog.")
    p_models.add_argument(
        "--source",
        choices=("official", "cache"),
        default="official",
        help="Catalog source: official (Codex CLI built-in OpenAI catalog, default) or cache (~/.codex/models_cache.json).",
    )
    p_models.add_argument(
        "--include-hidden",
        action="store_true",
        help="Include hidden/internal models when querying the official catalog.",
    )
    p_models.add_argument("--json", action="store_true", help="Output as JSON.")

    # status
    p_status = sub.add_parser("status", help="Show full environment, timeout, and backend status.")
    p_status.add_argument("--json", action="store_true", help="Output as JSON.")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "run":
        return handle_execute(args, action="run")
    if args.command == "resume":
        return handle_execute(args, action="resume")
    if args.command == "fork":
        return handle_execute(args, action="fork")
    if args.command == "steer":
        return handle_steer(args)
    if args.command == "daemon":
        return handle_daemon(args)
    if args.command == "models":
        return handle_models(args)
    if args.command == "status":
        return handle_status(args)

    parser.print_help()
    return EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
