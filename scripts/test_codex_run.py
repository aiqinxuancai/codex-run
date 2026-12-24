#!/usr/bin/env python3
"""Unit tests for codex_run.py (Python 3.9+ stdlib unittest, zero third-party deps)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import unittest
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import codex_run as cr  # noqa: E402


def _make_fake_codex_launcher(tmp_dir: Path, body: str) -> Path:
    """Create a cross-platform executable wrapper running a small Python script."""
    py_script = tmp_dir / "fake_codex.py"
    py_script.write_text(body, encoding="utf-8")
    if sys.platform == "win32":
        launcher = tmp_dir / "fake_codex.cmd"
        launcher.write_text(f'@echo off\r\n"{sys.executable}" "{py_script}" %*\r\n', encoding="utf-8")
        return launcher
    launcher = tmp_dir / "fake_codex.sh"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py_script}" "$@"\n', encoding="utf-8")
    os.chmod(launcher, 0o755)
    return launcher


class TestConfigAndResolution(unittest.TestCase):
    def test_toml_fallback_and_secret_redaction(self) -> None:
        raw = """
# comment
model_provider = "custom"
model = "gpt-5.4"
model_reasoning_effort = "xhigh"
model_context_window = 1000000
model_auto_compact_token_limit = 900000
sandbox_mode = "danger-full-access"

[model_providers.custom]
name = "demo-provider"
wire_api = "responses"
requires_openai_auth = false
experimental_bearer_token = "sk-super-secret-token"
"""
        parsed = cr.parse_toml_fallback(raw)
        self.assertEqual(parsed["model"], "gpt-5.4")
        self.assertEqual(parsed["model_reasoning_effort"], "xhigh")
        self.assertEqual(parsed["model_providers"]["custom"]["requires_openai_auth"], False)

        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            (home / "config.toml").write_text(raw, encoding="utf-8")
            (home / "models_cache.json").write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "slug": "gpt-6.1-sol",
                                "default_reasoning_level": "low",
                                "context_window": 500000,
                                "max_context_window": 872000,
                                "effective_context_window_percent": 95,
                                "supported_reasoning_levels": [
                                    {"effort": "low"},
                                    {"effort": "medium"},
                                    {"effort": "high"},
                                    {"effort": "xhigh"},
                                    {"effort": "max"},
                                    {"effort": "ultra"},
                                ],
                            },
                            {
                                "id": "gpt-6.2-sol",
                                "defaultReasoningEffort": "none",
                                "supportedReasoningEfforts": [{"reasoningEffort": "none"}],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            cfg = cr.load_codex_config(home)
            self.assertEqual(cfg["model"], "gpt-5.4")
            self.assertEqual(cfg["model_reasoning_effort"], "xhigh")
            self.assertEqual(cfg["model_context_window"], 1000000)
            self.assertEqual(cfg["model_auto_compact_token_limit"], 900000)
            self.assertEqual(cfg["provider_name"], "demo-provider")
            self.assertEqual(cfg["cached_models"], ["gpt-6.1-sol", "gpt-6.2-sol"])
            self.assertEqual(
                cfg["cached_model_details"][0]["supported_efforts"],
                ["low", "medium", "high", "xhigh", "max", "ultra"],
            )
            self.assertEqual(cfg["cached_model_details"][0]["context_window"], 500000)
            self.assertEqual(cfg["cached_model_details"][0]["max_context_window"], 872000)
            self.assertEqual(cfg["cached_model_details"][0]["effective_context_window_percent"], 95)
            self.assertEqual(cfg["cached_model_details"][1]["default_effort"], "none")
            self.assertEqual(cfg["cached_model_details"][1]["supported_efforts"], ["none"])
            # Ensure no secret ever leaks into serialized config dictionary.
            self.assertNotIn("sk-super-secret-token", json.dumps(cfg))

    def test_model_and_effort_precedence(self) -> None:
        cfg = {"model": "cfg-model", "model_reasoning_effort": "medium"}
        old_rm = os.environ.pop("CODEX_RUN_MODEL", None)
        old_re = os.environ.pop("CODEX_RUN_EFFORT", None)
        old_m = os.environ.pop("CODEX_DELEGATE_MODEL", None)
        old_e = os.environ.pop("CODEX_DELEGATE_EFFORT", None)
        old_cm = os.environ.pop("CODEX_MODEL", None)
        old_ce = os.environ.pop("CODEX_EFFORT", None)
        try:
            self.assertEqual(cr.resolve_model_and_effort(None, None, cfg), ("cfg-model", "medium"))
            os.environ["CODEX_DELEGATE_MODEL"] = "env-model"
            os.environ["CODEX_DELEGATE_EFFORT"] = "high"
            self.assertEqual(cr.resolve_model_and_effort(None, None, cfg), ("env-model", "high"))
            os.environ["CODEX_RUN_MODEL"] = "run-env-model"
            os.environ["CODEX_RUN_EFFORT"] = "max"
            self.assertEqual(cr.resolve_model_and_effort(None, None, cfg), ("run-env-model", "max"))
            self.assertEqual(cr.resolve_model_and_effort("cli-model", "xhigh", cfg), ("cli-model", "xhigh"))
        finally:
            for k, v in (
                ("CODEX_RUN_MODEL", old_rm),
                ("CODEX_RUN_EFFORT", old_re),
                ("CODEX_DELEGATE_MODEL", old_m),
                ("CODEX_DELEGATE_EFFORT", old_e),
                ("CODEX_MODEL", old_cm),
                ("CODEX_EFFORT", old_ce),
            ):
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_context_limits_resolution_validation_and_warnings(self) -> None:
        env_keys = (
            "CODEX_RUN_CONTEXT_WINDOW",
            "CODEX_DELEGATE_CONTEXT_WINDOW",
            "CODEX_RUN_AUTO_COMPACT_LIMIT",
            "CODEX_DELEGATE_AUTO_COMPACT_LIMIT",
        )
        saved = {k: os.environ.pop(k, None) for k in env_keys}
        try:
            # Optional by default -> (None, None)
            self.assertEqual(cr.resolve_context_limits(None, None), (None, None))

            # Precedence: CLI > CODEX_RUN_* > CODEX_DELEGATE_*
            os.environ["CODEX_DELEGATE_CONTEXT_WINDOW"] = "500000"
            os.environ["CODEX_DELEGATE_AUTO_COMPACT_LIMIT"] = "450000"
            self.assertEqual(cr.resolve_context_limits(None, None), (500000, 450000))

            os.environ["CODEX_RUN_CONTEXT_WINDOW"] = "872000"
            os.environ["CODEX_RUN_AUTO_COMPACT_LIMIT"] = "780000"
            self.assertEqual(cr.resolve_context_limits(None, None), (872000, 780000))

            self.assertEqual(cr.resolve_context_limits(1000000, 900000), (1000000, 900000))

            # auto_compact_limit must be strictly less than context_window
            with self.assertRaises(ValueError):
                cr.resolve_context_limits(500000, 500000)
            with self.assertRaises(ValueError):
                cr.resolve_context_limits(500000, 600000)

            # Invalid env values fail loudly
            os.environ["CODEX_RUN_CONTEXT_WINDOW"] = "not-a-number"
            with self.assertRaises(ValueError):
                cr.resolve_context_limits(None, None)
            os.environ["CODEX_RUN_CONTEXT_WINDOW"] = "0"
            with self.assertRaises(ValueError):
                cr.resolve_context_limits(None, None)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # Advisory warnings when exceeding cached model bounds
        cfg = {
            "cached_model_details": [
                {"slug": "gpt-5.6-sol", "context_window": 272000, "max_context_window": 872000},
                {"slug": "gpt-6-astra", "context_window": 1050000, "max_context_window": 1050000},
            ]
        }
        self.assertEqual(cr.check_context_limit_warnings("gpt-5.6-sol", None, None, cfg), [])
        self.assertEqual(cr.check_context_limit_warnings("gpt-5.6-sol", 872000, 780000, cfg), [])
        self.assertEqual(cr.check_context_limit_warnings("gpt-6-astra", 1000000, 900000, cfg), [])
        warns = cr.check_context_limit_warnings("gpt-5.6-sol", 1000000, 900000, cfg)
        self.assertEqual(len(warns), 2)
        self.assertIn("max_context_window=872000", warns[0])
        self.assertIn("--auto-compact-limit=900000", warns[1])

        # Enrich official model list with cached context window metadata
        enriched = cr._enrich_model_context_from_cache(
            [{"slug": "gpt-5.6-sol", "default_effort": "low", "supported_efforts": ["low"]}],
            cfg["cached_model_details"],
        )
        self.assertEqual(enriched[0]["context_window"], 272000)
        self.assertEqual(enriched[0]["max_context_window"], 872000)


class TestArgumentAssemblyAndSchema(unittest.TestCase):
    def test_audit_schema_strict_openai_compliance(self) -> None:
        self.assertTrue(cr.DEFAULT_AUDIT_SCHEMA.is_file())
        schema = json.loads(cr.DEFAULT_AUDIT_SCHEMA.read_text(encoding="utf-8"))

        def _check_strict_objects(node: Any, path: str = "$") -> None:
            if not isinstance(node, dict):
                return
            if node.get("type") == "object":
                self.assertIs(
                    node.get("additionalProperties"),
                    False,
                    f"{path} must set additionalProperties=false for Responses API strict schema",
                )
                props = set((node.get("properties") or {}).keys())
                req = set(node.get("required") or [])
                self.assertEqual(props, req, f"{path} required fields must match all properties")
            for k, v in node.items():
                if isinstance(v, dict):
                    _check_strict_objects(v, f"{path}.{k}")
                elif isinstance(v, list):
                    for idx, item in enumerate(v):
                        _check_strict_objects(item, f"{path}.{k}[{idx}]")

        _check_strict_objects(schema)
        finding_props = schema["properties"]["findings"]["items"]["properties"]
        for expected_field in ("severity", "file_line", "trigger", "impact", "minimal_fix"):
            self.assertIn(expected_field, finding_props)

    def test_build_exec_args_dev_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td) / "repo"
            tdir = Path(td) / "target"
            cwd.mkdir()
            result_md = Path(td) / "result.md"

            args = cr.build_exec_args(
                action="run",
                cwd=str(cwd),
                sandbox="workspace-write",
                result_path=result_md,
                model="gpt-6.1-sol",
                effort="ultra",
                target_dir=str(tdir),
            )
            self.assertEqual(args[0], "exec")
            self.assertIn("-s", args)
            self.assertEqual(args[args.index("-s") + 1], "workspace-write")
            self.assertIn('sandbox_mode="workspace-write"', args)
            self.assertIn('approval_policy="never"', args)
            self.assertIn('model_reasoning_effort="ultra"', args)
            self.assertIn("--add-dir", args)
            self.assertEqual(args[args.index("--add-dir") + 1], str(tdir.resolve()))
            self.assertNotIn("--ephemeral", args)
            self.assertFalse(any(a.startswith("model_context_window=") for a in args))
            self.assertFalse(any(a.startswith("model_auto_compact_token_limit=") for a in args))
            self.assertEqual(args[-1], "-")

    def test_context_limit_cli_and_exec_args(self) -> None:
        parser = cr.build_parser()
        ns_default = parser.parse_args(["run", "--mode", "review", "--cwd", ".", "--prompt", "hi"])
        self.assertIsNone(ns_default.context_window)
        self.assertIsNone(ns_default.auto_compact_limit)

        ns_set = parser.parse_args(
            [
                "run",
                "--mode",
                "dev",
                "--cwd",
                ".",
                "--model",
                "gpt-5.6-sol",
                "--context-window",
                "1000000",
                "--auto-compact-limit",
                "900000",
                "--prompt",
                "hi",
            ]
        )
        self.assertEqual(ns_set.context_window, 1000000)
        self.assertEqual(ns_set.auto_compact_limit, 900000)

        for bad in ("0", "-100", "abc", "100.5", ""):
            with self.assertRaises(cr.argparse.ArgumentTypeError):
                cr.validate_positive_int(bad)

        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td) / "repo"
            cwd.mkdir()
            result_md = Path(td) / "result.md"

            run_args = cr.build_exec_args(
                action="run",
                cwd=str(cwd),
                sandbox="workspace-write",
                result_path=result_md,
                model="gpt-5.6-sol",
                context_window=1000000,
                auto_compact_limit=900000,
            )
            self.assertIn("model_context_window=1000000", run_args)
            self.assertIn("model_auto_compact_token_limit=900000", run_args)

            resume_args = cr.build_exec_args(
                action="resume",
                cwd=str(cwd),
                sandbox="read-only",
                result_path=result_md,
                thread_id="019d-test-uuid",
                context_window=872000,
                auto_compact_limit=780000,
            )
            r_idx = resume_args.index("resume")
            self.assertGreater(resume_args.index("model_context_window=872000"), r_idx)
            self.assertGreater(resume_args.index("model_auto_compact_token_limit=780000"), r_idx)

            with self.assertRaises(ValueError):
                cr.build_exec_args(
                    action="run",
                    cwd=str(cwd),
                    sandbox="read-only",
                    result_path=result_md,
                    context_window=500000,
                    auto_compact_limit=500000,
                )

    def test_effort_parser_accepts_ultra_none_custom_and_rejects_invalid(self) -> None:
        parser = cr.build_parser()
        for eff in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "custom-tier"):
            ns = parser.parse_args(["run", "--mode", "review", "--cwd", ".", "--effort", eff, "--prompt", "hi"])
            self.assertEqual(ns.effort, eff)
        for bad in ("", "   ", 'high"; rm -rf /', "two words"):
            with self.assertRaises(cr.argparse.ArgumentTypeError):
                cr.validate_effort(bad)
        m_ns = parser.parse_args(["models"])
        self.assertEqual(m_ns.source, "official")
        self.assertFalse(m_ns.include_hidden)
        m_ns2 = parser.parse_args(["models", "--source", "cache", "--include-hidden", "--json"])
        self.assertEqual(m_ns2.source, "cache")
        self.assertTrue(m_ns2.include_hidden)
        self.assertTrue(m_ns2.json)

    def test_build_exec_args_audit_read_only_and_resume_fork(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td) / "repo"
            tdir = Path(td) / "target"
            cwd.mkdir()
            result_md = Path(td) / "result.md"

            audit_args = cr.build_exec_args(
                action="run",
                cwd=str(cwd),
                sandbox="read-only",
                result_path=result_md,
                schema_path=cr.DEFAULT_AUDIT_SCHEMA,
                target_dir=str(tdir),
            )
            self.assertEqual(audit_args[audit_args.index("-s") + 1], "read-only")
            self.assertIn("--output-schema", audit_args)
            # read-only must NOT pass --add-dir
            self.assertNotIn("--add-dir", audit_args)
            self.assertNotIn("--ephemeral", audit_args)

            resume_args = cr.build_exec_args(
                action="resume",
                cwd=str(cwd),
                sandbox="read-only",
                result_path=result_md,
                thread_id="019d-test-uuid",
            )
            r_idx = resume_args.index("resume")
            # Parent options -C and -s must precede `resume`
            self.assertLess(resume_args.index("-C"), r_idx)
            self.assertLess(resume_args.index("-s"), r_idx)
            # Subcommand flags and positional thread_id + "-" must follow `resume`
            self.assertGreater(resume_args.index("--json"), r_idx)
            self.assertEqual(resume_args[-2], "019d-test-uuid")
            self.assertEqual(resume_args[-1], "-")

            fork_args = cr.build_exec_args(
                action="fork",
                cwd=str(cwd),
                sandbox="workspace-write",
                result_path=result_md,
                thread_id="019d-src-uuid",
            )
            self.assertIn("fork", fork_args)
            self.assertEqual(fork_args[-2], "019d-src-uuid")
            self.assertEqual(fork_args[-1], "-")

    def test_resolve_execution_parameters_defaults_and_resume_inheritance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = cr.StateStore(Path(td) / "state")
            mode, sandbox, schema, timeout, idle = cr.resolve_execution_parameters(
                action="run",
                mode="audit",
                sandbox=None,
                thread_id=None,
                output_schema=None,
                no_default_schema=False,
                timeout=None,
                idle_timeout=None,
                state=state,
            )
            self.assertEqual(mode, "audit")
            self.assertEqual(sandbox, "read-only")
            self.assertEqual(schema, cr.DEFAULT_AUDIT_SCHEMA)
            self.assertGreaterEqual(timeout, 2700)
            self.assertGreaterEqual(idle, 600)

            # Untracked resume defaults strictly to read-only
            _, r_sb, _, _, _ = cr.resolve_execution_parameters(
                action="resume",
                mode=None,
                sandbox=None,
                thread_id="unknown-thread",
                output_schema=None,
                no_default_schema=False,
                timeout=None,
                idle_timeout=None,
                state=state,
            )
            self.assertEqual(r_sb, "read-only")

            # Tracked dev thread inherits workspace-write on resume
            state.upsert_thread("dev-tid-1", {"mode": "dev", "sandbox": "workspace-write"})
            r_mode, r_sb2, _, _, _ = cr.resolve_execution_parameters(
                action="resume",
                mode=None,
                sandbox=None,
                thread_id="dev-tid-1",
                output_schema=None,
                no_default_schema=False,
                timeout=None,
                idle_timeout=None,
                state=state,
            )
            self.assertEqual(r_mode, "dev")
            self.assertEqual(r_sb2, "workspace-write")

    def test_windows_cmd_wrapper_and_env(self) -> None:
        wrapped = cr.build_codex_argv(r"C:\npm\codex.cmd", ["exec", "--json"], platform="win32")
        self.assertEqual(wrapped[1:4], ["/d", "/c", r"C:\npm\codex.cmd"])
        direct = cr.build_codex_argv(r"C:\bin\codex.exe", ["exec", "--json"], platform="win32")
        self.assertEqual(direct, [r"C:\bin\codex.exe", "exec", "--json"])

        with tempfile.TemporaryDirectory() as td:
            env = cr.build_subprocess_env(
                extra_env={"FOO": "bar"},
                target_dir=td,
                base_env={},
            )
            self.assertEqual(env["PYTHONUTF8"], "1")
            self.assertEqual(env["PYTHONIOENCODING"], "utf-8")
            self.assertEqual(env["CARGO_TARGET_DIR"], str(Path(td).resolve()))
            self.assertEqual(env["CODEX_TARGET_DIR"], str(Path(td).resolve()))
            self.assertEqual(env["FOO"], "bar")


class TestJsonlParserAndPromptInput(unittest.TestCase):
    def test_parse_exec_jsonl_events(self) -> None:
        ev1 = cr.parse_exec_event('{"type":"thread.started","thread_id":"tid-123"}')
        assert ev1 is not None
        self.assertEqual(ev1.kind, "thread_started")
        self.assertEqual(ev1.thread_id, "tid-123")

        ev2 = cr.parse_exec_event(
            '{"type":"item.completed","item":{"type":"command_execution","command":"pytest -q","status":"completed","exit_code":0}}'
        )
        assert ev2 is not None
        self.assertEqual(ev2.kind, "command")
        self.assertTrue(ev2.command_completed)
        self.assertIn("exit=0", ev2.summary or "")

        ev3 = cr.parse_exec_event(
            '{"type":"item.completed","item":{"type":"file_change","changes":[{"path":"a.py","kind":"update"},{"path":"b.py","kind":"add"}]}}'
        )
        assert ev3 is not None
        self.assertEqual(ev3.files_changed_count, 2)

        ev4 = cr.parse_exec_event(
            '{"type":"item.completed","item":{"type":"agent_message","text":"All checks passed."}}'
        )
        assert ev4 is not None
        self.assertEqual(ev4.kind, "agent_message")
        self.assertEqual(ev4.text, "All checks passed.")

        ev5 = cr.parse_exec_event(
            '{"type":"turn.completed","usage":{"input_tokens":10000,"cached_input_tokens":9200,"output_tokens":500,"reasoning_output_tokens":120}}'
        )
        assert ev5 is not None
        self.assertEqual(ev5.kind, "turn_completed")
        stats = cr.TokenStats()
        stats.update_from_dict(ev5.usage or {})
        self.assertEqual(stats.cache_hit_pct, 92.0)
        self.assertIn("92.0%", stats.format_compact())

        ev_warn = cr.parse_exec_event(
            '{"type":"item.completed","item":{"type":"error","message":"Under-development features enabled: standalone_web_search"}}'
        )
        assert ev_warn is not None
        self.assertEqual(ev_warn.kind, "warning")
        self.assertIsNone(ev_warn.error)

        ev_bad = cr.parse_exec_event("not json noise line")
        assert ev_bad is not None
        self.assertEqual(ev_bad.kind, "unknown")

    def test_prompt_loading_utf8_and_metacharacters(self) -> None:
        tricky = '请检查 "$env:PATH" & `backticks` \'single\' "double"\n多行测试'
        with tempfile.TemporaryDirectory() as td:
            pf = Path(td) / "prompt.md"
            pf.write_text(tricky, encoding="utf-8")
            self.assertEqual(cr.read_prompt(None, str(pf)), tricky)
        self.assertEqual(cr.read_prompt(None, None, stdin_stream=io.StringIO(tricky)), tricky)
        self.assertEqual(cr.read_prompt(None, "-", stdin_stream=io.StringIO(tricky)), tricky)
        with self.assertRaises(ValueError):
            cr.read_prompt("a", "b")
        with self.assertRaises(ValueError):
            cr.read_prompt("   ", None)


class TestExecLifecycleAndTimeouts(unittest.TestCase):
    def test_exec_run_resume_and_fork_end_to_end_mocked(self) -> None:
        fake_body = r"""
import json, pathlib, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
out_file = None
if "-o" in args:
    out_file = pathlib.Path(args[args.index("-o") + 1])

is_resume = "resume" in args
is_fork = "fork" in args
if is_resume:
    tid = args[-2]
    msg = f"RESUMED({tid}): {prompt.strip()}"
    print(json.dumps({"type": "thread.started", "thread_id": tid}), flush=True)
elif is_fork:
    src = args[-2]
    tid = "forked-thread-999"
    msg = f"FORKED({src}->{tid}): {prompt.strip()}"
    print(json.dumps({"type": "thread.started", "thread_id": tid}), flush=True)
else:
    tid = "thread-init-001"
    msg = f"INITIAL: {prompt.strip()}"
    print(json.dumps({"type": "thread.started", "thread_id": tid}), flush=True)

print(json.dumps({"type": "turn.started", "turn_id": "turn-1"}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "echo hi", "status": "completed", "exit_code": 0}}), flush=True)
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": msg}}), flush=True)
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 900 if is_resume else 0, "output_tokens": 80}}), flush=True)
if out_file is not None:
    out_file.write_text(msg + "\n", encoding="utf-8")
"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = _make_fake_codex_launcher(root, fake_body)
            repo = root / "repo"
            repo.mkdir()
            state = cr.StateStore(root / "state")

            # 1. Run
            announced: List[str] = []
            art1 = cr.RunArtifacts("review", str(root / "art1"))
            res1 = cr.execute_via_exec(
                codex_bin=str(launcher),
                action="run",
                mode="review",
                cwd=str(repo),
                sandbox="read-only",
                prompt='中文测试 "$PATH" & quotes',
                model="gpt-5.4",
                effort="medium",
                schema_path=None,
                thread_id=None,
                add_dirs=(),
                target_dir=None,
                extra_env={},
                timeout_sec=30,
                idle_timeout_sec=15,
                skip_git_repo_check=True,
                artifacts=art1,
                state=state,
                on_thread_id=announced.append,
            )
            self.assertEqual(res1.exit_code, 0)
            self.assertEqual(res1.thread_id, "thread-init-001")
            self.assertEqual(announced, ["thread-init-001"])
            self.assertEqual(res1.commands_run, 1)
            self.assertIn('中文测试 "$PATH" & quotes', art1.read_result())
            self.assertIn("thread.started", art1.progress_log.read_text(encoding="utf-8"))

            # 2. Resume
            announced2: List[str] = []
            art2 = cr.RunArtifacts("resume-review", str(root / "art2"))
            res2 = cr.execute_via_exec(
                codex_bin=str(launcher),
                action="resume",
                mode="review",
                cwd=str(repo),
                sandbox="read-only",
                prompt="继续补充结论",
                model="gpt-5.4",
                effort="medium",
                schema_path=None,
                thread_id="thread-init-001",
                add_dirs=(),
                target_dir=None,
                extra_env={},
                timeout_sec=30,
                idle_timeout_sec=15,
                skip_git_repo_check=True,
                artifacts=art2,
                state=state,
                on_thread_id=announced2.append,
            )
            self.assertEqual(res2.exit_code, 0)
            self.assertEqual(res2.thread_id, "thread-init-001")
            self.assertEqual(res2.tokens.cache_hit_pct, 90.0)
            self.assertIn("RESUMED(thread-init-001): 继续补充结论", art2.read_result())

            # 3. Fork must announce the NEW forked thread id, not the source id
            announced3: List[str] = []
            art3 = cr.RunArtifacts("fork-review", str(root / "art3"))
            res3 = cr.execute_via_exec(
                codex_bin=str(launcher),
                action="fork",
                mode="review",
                cwd=str(repo),
                sandbox="read-only",
                prompt="探索替代方案",
                model="gpt-5.4",
                effort="medium",
                schema_path=None,
                thread_id="thread-init-001",
                add_dirs=(),
                target_dir=None,
                extra_env={},
                timeout_sec=30,
                idle_timeout_sec=15,
                skip_git_repo_check=True,
                artifacts=art3,
                state=state,
                on_thread_id=announced3.append,
            )
            self.assertEqual(res3.exit_code, 0)
            self.assertEqual(res3.thread_id, "forked-thread-999")
            self.assertEqual(announced3, ["forked-thread-999"])
            self.assertIn("FORKED(thread-init-001->forked-thread-999)", art3.read_result())

    def test_idle_watchdog_timeout_and_resume_recovery(self) -> None:
        fake_hang = r"""
import json, sys, time
_ = sys.stdin.read()
print(json.dumps({"type": "thread.started", "thread_id": "tid-idle-777"}), flush=True)
time.sleep(30)
"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = _make_fake_codex_launcher(root, fake_hang)
            repo = root / "repo"
            repo.mkdir()
            state = cr.StateStore(root / "state")
            art = cr.RunArtifacts("dev", str(root / "art_idle"))

            res = cr.execute_via_exec(
                codex_bin=str(launcher),
                action="run",
                mode="dev",
                cwd=str(repo),
                sandbox="workspace-write",
                prompt="test idle timeout",
                model=None,
                effort=None,
                schema_path=None,
                thread_id=None,
                add_dirs=(),
                target_dir=None,
                extra_env={},
                timeout_sec=20,
                idle_timeout_sec=2,
                skip_git_repo_check=True,
                artifacts=art,
                state=state,
                on_thread_id=lambda _tid: None,
            )
            self.assertEqual(res.status, "timeout_idle")
            self.assertEqual(res.exit_code, cr.EXIT_TIMEOUT_IDLE)
            self.assertEqual(res.thread_id, "tid-idle-777")
            summary = res.to_summary_dict()
            self.assertIn("resume tid-idle-777", summary["resume_cmd"] or "")

    def test_wall_clock_timeout(self) -> None:
        fake_chatty = r"""
import json, sys, time
_ = sys.stdin.read()
print(json.dumps({"type": "thread.started", "thread_id": "tid-wall-888"}), flush=True)
for i in range(40):
    print(json.dumps({"type": "item.started", "item": {"type": "command_execution", "command": f"step {i}"}}), flush=True)
    time.sleep(0.25)
"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            launcher = _make_fake_codex_launcher(root, fake_chatty)
            repo = root / "repo"
            repo.mkdir()
            state = cr.StateStore(root / "state")
            art = cr.RunArtifacts("dev", str(root / "art_wall"))

            res = cr.execute_via_exec(
                codex_bin=str(launcher),
                action="run",
                mode="dev",
                cwd=str(repo),
                sandbox="workspace-write",
                prompt="test wall timeout",
                model=None,
                effort=None,
                schema_path=None,
                thread_id=None,
                add_dirs=(),
                target_dir=None,
                extra_env={},
                timeout_sec=2,
                idle_timeout_sec=10,
                skip_git_repo_check=True,
                artifacts=art,
                state=state,
                on_thread_id=lambda _tid: None,
            )
            self.assertEqual(res.status, "timeout_wall")
            self.assertEqual(res.exit_code, cr.EXIT_TIMEOUT_WALL)
            self.assertEqual(res.thread_id, "tid-wall-888")
            self.assertIn("resume tid-wall-888", res.to_summary_dict()["resume_cmd"] or "")


class TestWebSocketAndAppServerBackend(unittest.TestCase):
    def test_ws_frame_encode_decode_sizes(self) -> None:
        for size in (0, 5, 125, 126, 512, 70000):
            payload = ("A" * size).encode("utf-8")
            raw = cr.encode_ws_frame(0x1, payload, mask_key=b"\x12\x34\x56\x78")
            stream = io.BytesIO(raw)
            fin, op, decoded = cr.decode_ws_frame(stream.read)
            self.assertTrue(fin)
            self.assertEqual(op, 0x1)
            self.assertEqual(decoded, payload)

    def test_ws_loopback_handshake_ping_and_fragments(self) -> None:
        # Attempt real TCP loopback first; in network-restricted sandboxes (e.g. WinError 10013),
        # transparently verify the exact same WebSocketClient state machine over an in-memory socket mock.
        try:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.bind(("127.0.0.1", 0))
            port = server.getsockname()[1]
            server.listen(1)
            probe = socket.create_connection(("127.0.0.1", port), timeout=1.0)
            accepted, _ = server.accept()
            probe.close()
            accepted.close()
            can_loopback = True
        except OSError:
            can_loopback = False
            try:
                server.close()
            except Exception:
                pass

        if not can_loopback:
            class _InMemorySocket:
                def __init__(self) -> None:
                    self.sent: List[bytes] = []
                    self.inbox = bytearray()
                    self.closed = False

                def settimeout(self, _t: float) -> None:
                    pass

                def sendall(self, data: bytes) -> None:
                    self.sent.append(data)

                def recv(self, n: int) -> bytes:
                    if not self.inbox:
                        return b""
                    out = bytes(self.inbox[:n])
                    del self.inbox[:n]
                    return out

                def close(self) -> None:
                    self.closed = True

            fake = _InMemorySocket()
            # Preload server->client Ping + two fragmented text frames ("hello " + "world")
            fake.inbox.extend(bytes([0x89, 0x04]) + b"ping")
            fake.inbox.extend(bytes([0x01, 6]) + b"hello ")
            fake.inbox.extend(bytes([0x80, 5]) + b"world")
            ws = cr.WebSocketClient(fake)  # type: ignore[arg-type]
            ws.send_text("world")
            reply = ws.recv_text(timeout=1.0)
            self.assertEqual(reply, "hello world")
            # Confirm client sent initial text frame AND Pong response to server Ping
            ops = [cr.decode_ws_frame(io.BytesIO(raw).read)[1] for raw in fake.sent]
            self.assertEqual(ops, [0x1, 0xA])
            ws.close()
            return

        received_auth: List[str] = []

        def _serve() -> None:
            conn, _ = server.accept()
            try:
                data = b""
                while b"\r\n\r\n" not in data:
                    data += conn.recv(4096)
                headers: Dict[str, str] = {}
                for line in data.decode("iso-8859-1").split("\r\n")[1:]:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        headers[k.strip().lower()] = v.strip()
                received_auth.append(headers.get("authorization", ""))
                accept = base64.b64encode(
                    hashlib.sha1((headers["sec-websocket-key"] + cr.WS_GUID).encode("ascii")).digest()
                ).decode("ascii")
                conn.sendall(
                    (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    ).encode("ascii")
                )
                # Read client text frame
                def _read_exact(n: int) -> bytes:
                    buf = bytearray()
                    while len(buf) < n:
                        c = conn.recv(n - len(buf))
                        if not c:
                            break
                        buf.extend(c)
                    return bytes(buf)

                _, _, client_msg = cr.decode_ws_frame(_read_exact)
                # Send a Ping frame (unmasked server->client) followed by fragmented text response
                conn.sendall(bytes([0x89, 0x04]) + b"ping")
                # Expect client pong
                _, pong_op, pong_payload = cr.decode_ws_frame(_read_exact)
                assert pong_op == 0xA and pong_payload == b"ping"
                # Send two fragments: fin=0 opcode=1 ("hello "), fin=1 opcode=0 (client_msg)
                p1 = b"hello "
                p2 = client_msg
                conn.sendall(bytes([0x01, len(p1)]) + p1)
                conn.sendall(bytes([0x80, len(p2)]) + p2)
            finally:
                conn.close()
                server.close()

        t = threading.Thread(target=_serve, daemon=True)
        t.start()
        ws = cr.WebSocketClient.connect(f"ws://127.0.0.1:{port}", bearer_token="tok-123", timeout=3.0)
        try:
            ws.send_text("world")
            reply = ws.recv_text(timeout=3.0)
            self.assertEqual(reply, "hello world")
            self.assertEqual(received_auth, ["Bearer tok-123"])
        finally:
            ws.close()
            t.join(timeout=3.0)

    def test_app_server_backend_turn_and_server_request_decline(self) -> None:
        class MockTransport(cr.JsonRpcTransport):
            def __init__(self) -> None:
                self.sent: List[Dict[str, Any]] = []
                self.inbox: List[Dict[str, Any]] = []

            def send_msg(self, obj: Dict[str, Any]) -> None:
                self.sent.append(obj)
                method = obj.get("method")
                req_id = obj.get("id")
                if method == "thread/start":
                    self.inbox.append({"id": req_id, "result": {"thread": {"id": "app-tid-1"}}})
                elif method == "turn/start":
                    self.inbox.append({"id": req_id, "result": {"turn": {"id": "app-turn-1"}}})
                    # Simulate server request (must be declined without hanging), delta, token usage, completion
                    self.inbox.extend(
                        [
                            {"id": 99, "method": "item/commandExecution/requestApproval", "params": {}},
                            {
                                "method": "item/agentMessage/delta",
                                "params": {"threadId": "app-tid-1", "delta": "Structured "},
                            },
                            {
                                "method": "item/agentMessage/delta",
                                "params": {"threadId": "app-tid-1", "delta": "OK"},
                            },
                            {
                                "method": "thread/tokenUsage/updated",
                                "params": {
                                    "threadId": "app-tid-1",
                                    "tokenUsage": {
                                        "total": {
                                            "inputTokens": 2000,
                                            "cachedInputTokens": 1800,
                                            "outputTokens": 150,
                                            "reasoningOutputTokens": 40,
                                        }
                                    },
                                },
                            },
                            {
                                "method": "turn/completed",
                                "params": {
                                    "threadId": "app-tid-1",
                                    "turn": {"id": "app-turn-1", "status": "completed", "items": []},
                                },
                            },
                        ]
                    )

            def recv_msg(self, timeout: float = 0.5) -> Optional[Dict[str, Any]]:
                if self.inbox:
                    return self.inbox.pop(0)
                return None

            def close(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            repo.mkdir()
            state = cr.StateStore(root / "state")
            art = cr.RunArtifacts("review", str(root / "art_app"))
            transport = MockTransport()
            client = cr.AppServerClient(transport)
            announced: List[str] = []

            res = cr.execute_via_app_server(
                client=client,
                backend_label="app-server-daemon",
                action="run",
                mode="review",
                cwd=str(repo),
                sandbox="read-only",
                prompt="check app-server",
                model="gpt-5.4",
                effort="high",
                schema_path=None,
                thread_id=None,
                add_dirs=(),
                target_dir=None,
                timeout_sec=20,
                idle_timeout_sec=10,
                artifacts=art,
                state=state,
                on_thread_id=announced.append,
            )
            self.assertEqual(res.exit_code, 0)
            self.assertEqual(res.thread_id, "app-tid-1")
            self.assertEqual(announced, ["app-tid-1"])
            self.assertEqual(res.tokens.cache_hit_pct, 90.0)
            self.assertEqual(art.read_result().strip(), "Structured OK")
            # Confirm unexpected server request received an RPC error response
            declines = [m for m in transport.sent if m.get("id") == 99 and "error" in m]
            self.assertEqual(len(declines), 1)
            # Confirm thread/start explicitly requested non-ephemeral + read-only and omitted config when unset
            t_start = [m for m in transport.sent if m.get("method") == "thread/start"][0]
            self.assertIs(t_start["params"]["ephemeral"], False)
            self.assertEqual(t_start["params"]["sandbox"], "read-only")
            self.assertNotIn("config", t_start["params"])

            # Verify optional context window & auto-compact overrides are forwarded in thread/start config
            art2 = cr.RunArtifacts("review", str(root / "art_app_ctx"))
            transport2 = MockTransport()
            client2 = cr.AppServerClient(transport2)
            res2 = cr.execute_via_app_server(
                client=client2,
                backend_label="app-server-daemon",
                action="run",
                mode="review",
                cwd=str(repo),
                sandbox="read-only",
                prompt="check app-server context overrides",
                model="gpt-5.6-sol",
                effort="high",
                schema_path=None,
                thread_id=None,
                add_dirs=(),
                target_dir=None,
                timeout_sec=20,
                idle_timeout_sec=10,
                artifacts=art2,
                state=state,
                on_thread_id=lambda _tid: None,
                context_window=1000000,
                auto_compact_limit=900000,
            )
            self.assertEqual(res2.exit_code, 0)
            self.assertEqual(res2.context_window, 1000000)
            self.assertEqual(res2.auto_compact_limit, 900000)
            t_start2 = [m for m in transport2.sent if m.get("method") == "thread/start"][0]
            self.assertEqual(
                t_start2["params"].get("config"),
                {"model_context_window": 1000000, "model_auto_compact_token_limit": 900000},
            )
            summary2 = res2.to_summary_dict()
            self.assertEqual(summary2["context_window"], 1000000)
            self.assertEqual(summary2["auto_compact_limit"], 900000)
            self.assertIn("--context-window 1000000", summary2["resume_cmd"] or "")
            self.assertIn("--auto-compact-limit 900000", summary2["resume_cmd"] or "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
