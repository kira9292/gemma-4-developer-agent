#!/usr/bin/env python3
"""
validate_submission.py - Strict End-to-End ADK & swegemma Submission Validator.

Validates either an unpacked agent directory (--bundle) or a packaged zip archive (--zip)
against the real competition compiler (adk_submission + swegemma rules) on CPU before
burning GPU time or Kaggle submission slots.

Works both:
  1. Natively inside Kaggle / GPU containers where `adk_submission`, `swegemma`, and
     `google-adk` are installed.
  2. Locally on CPU-only hosts using the extracted `adk_submission` package and
     lightweight typed stubs ONLY when `google.adk` / `google.genai` are absent.
"""

from __future__ import annotations

import argparse
import dataclasses
import importlib.util
import json
import os
import re
import sys
import tempfile
import types
import zipfile
from pathlib import Path
from typing import Any

import yaml

# Canonical tool roster from swegemma 0.2.11
CORE_SWEGEMMA_TOOLS = (
    "run_command",
    "read_file",
    "edit_file",
    "write_file",
    "get_status",
    "submit_patch",
)
GRAPH_SWEGEMMA_TOOLS = (
    "search_similar_code",
    "get_code_neighbors",
    "get_code_subgraph",
)
ALL_OFFICIAL_TOOLS = CORE_SWEGEMMA_TOOLS + GRAPH_SWEGEMMA_TOOLS

ALLOWED_EXTENSIONS = {".yaml", ".yml", ".md", ".txt", ".py", ".json", ".safetensors"}
MAX_TOTAL_SIZE_BYTES = 3 * 1024 * 1024 * 1024  # 3 GiB
PERMITTED_MODELS = {
    "gemma-4-31b-it-qat-w4a16-ct",
    "gemma-4-12b-it-qat-w4a16-ct",
    "gemma-4-e4b-it",
    "gemma-4-e2b-it",
}

# Exact regex from google/adk/utils/instructions_utils.py (google-adk 1.36.1)
_ADK_TEMPLATE_RE = re.compile(r"\{+[^{}]*\}+")
_RAW_GEMMA_DELIMS = ('<|"|>', "<|tool_call>", "<tool_call|>")


def _is_valid_adk_state_name(var_name: str) -> bool:
    parts = var_name.split(":")
    if len(parts) == 1:
        return var_name.isidentifier()
    if len(parts) == 2 and parts[0] in ("app", "user", "temp"):
        return parts[1].isidentifier()
    return False


def extract_adk_state_placeholders(instruction: str) -> list[dict[str, Any]]:
    """Reproduces google-adk 1.36.1 instructions_utils template parsing."""
    hits: list[dict[str, Any]] = []
    for m in _ADK_TEMPLATE_RE.finditer(instruction):
        raw = m.group(0)
        inner = raw.lstrip("{").rstrip("}").strip()
        optional = False
        if inner.endswith("?"):
            optional = True
            inner = inner[:-1]
        if inner.startswith("artifact."):
            hits.append(
                {
                    "raw": raw,
                    "kind": "artifact",
                    "name": inner[len("artifact.") :],
                    "optional": optional,
                }
            )
        elif _is_valid_adk_state_name(inner):
            hits.append(
                {
                    "raw": raw,
                    "kind": "state",
                    "name": inner,
                    "optional": optional,
                }
            )
    return hits


def _normalize_model_name(name: str) -> str:
    val = name.strip()
    for prefix in ("openai/", "google/", "hosted_vllm/", "custom/"):
        if val.startswith(prefix):
            return val[len(prefix) :]
    return val


_DRY_RUN_STUBS_INSTALLED = False


def _has_module(mod_name: str) -> bool:
    if mod_name in sys.modules:
        return True
    top = mod_name.split(".")[0]
    try:
        return importlib.util.find_spec(top) is not None and importlib.util.find_spec(mod_name) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def _install_dry_run_stubs_if_needed() -> bool:
    """Install minimal google.adk / google.genai stubs ONLY when missing locally on CPU."""
    global _DRY_RUN_STUBS_INSTALLED
    if _DRY_RUN_STUBS_INSTALLED:
        return True
    if _has_module("google.adk") and _has_module("google.genai"):
        return False

    class _StubObj:
        def __init__(self, **kwargs: Any) -> None:
            for k, v in kwargs.items():
                setattr(self, k, v)
            self._kwargs = kwargs

    class BaseAgent(_StubObj):
        pass

    class Agent(BaseAgent):
        pass

    class SequentialAgent(BaseAgent):
        pass

    class ParallelAgent(BaseAgent):
        pass

    class LoopAgent(BaseAgent):
        pass

    class AgentTool(_StubObj):
        def __init__(self, agent: Any, skip_summarization: bool = False, **kwargs: Any) -> None:
            super().__init__(agent=agent, skip_summarization=skip_summarization, **kwargs)
            self.name = getattr(agent, "name", "agent_tool")
            self.description = getattr(agent, "description", "")

    class SkillToolset(_StubObj):
        pass

    class BaseCodeExecutor(_StubObj):
        pass

    class LiteLlm(_StubObj):
        def __init__(self, model: str = "", **kwargs: Any) -> None:
            super().__init__(model=model, _additional_args=dict(kwargs), **kwargs)

    class ThinkingConfig(_StubObj):
        pass

    class GenerateContentConfig(_StubObj):
        pass

    def _ensure_mod(mod_name: str, attrs: dict[str, Any] | None = None, is_pkg: bool = False) -> types.ModuleType:
        if mod_name in sys.modules:
            mod = sys.modules[mod_name]
        else:
            mod = types.ModuleType(mod_name)
            if is_pkg:
                mod.__path__ = []  # type: ignore[attr-defined]
            sys.modules[mod_name] = mod
        if attrs:
            for k, v in attrs.items():
                setattr(mod, k, v)
        return mod

    _ensure_mod("google", is_pkg=True)
    _ensure_mod("google.adk", is_pkg=True)
    _ensure_mod(
        "google.adk.agents",
        {"Agent": Agent, "LoopAgent": LoopAgent, "ParallelAgent": ParallelAgent, "SequentialAgent": SequentialAgent},
        is_pkg=True,
    )
    _ensure_mod("google.adk.agents.base_agent", {"BaseAgent": BaseAgent})
    _ensure_mod("google.adk.code_executors", is_pkg=True)
    _ensure_mod("google.adk.code_executors.base_code_executor", {"BaseCodeExecutor": BaseCodeExecutor})
    _ensure_mod("google.adk.models", is_pkg=True)
    _ensure_mod("google.adk.models.lite_llm", {"LiteLlm": LiteLlm})
    _ensure_mod("google.adk.tools", is_pkg=True)
    _ensure_mod("google.adk.tools.agent_tool", {"AgentTool": AgentTool})
    _ensure_mod("google.adk.tools.skill_toolset", {"SkillToolset": SkillToolset})

    types_mod = _ensure_mod(
        "google.genai.types",
        {"GenerateContentConfig": GenerateContentConfig, "ThinkingConfig": ThinkingConfig},
    )
    _ensure_mod("google.genai", {"types": types_mod}, is_pkg=True)
    _DRY_RUN_STUBS_INSTALLED = True
    return True


def _load_competition_libs(adk_pkg_dir: str | None) -> tuple[Any, Any, bool]:
    """Import adk_submission and limits (native if available, else local extracted adk_pkg + CPU stubs)."""
    used_stubs = _install_dry_run_stubs_if_needed()

    if not _has_module("adk_submission"):
        repo_root = Path(__file__).resolve().parent.parent
        candidates = [
            Path(adk_pkg_dir) if adk_pkg_dir else repo_root / "eval_data" / "adk_pkg",
            repo_root / "eval_data" / "adk_pkg",
            Path("/tmp/nov9_pm/datasets/raymond/adk_pkg"),
            Path("/tmp/nov9_datasets/adk_pkg"),
        ]
        for cand in candidates:
            if (cand / "adk_submission").is_dir():
                sys.path.insert(0, str(cand))
                break

    import adk_submission  # type: ignore

    if _has_module("swegemma.config"):
        from swegemma.config import build_submission_limits  # type: ignore

        limits, gen_constraints = build_submission_limits()
    else:
        # Mirror swegemma 0.2.11 build_submission_limits() cleanly when swegemma isn't installed locally
        limits = adk_submission.SubmissionLimits(
            max_total_size_bytes=MAX_TOTAL_SIZE_BYTES,
            max_yaml_size_bytes=50 * 1024 * 1024,
            max_skill_size_bytes=50 * 1024 * 1024,
            max_file_count=10_000,
            max_yaml_files=1_000,
            max_instruction_chars=1_000_000,
            max_total_instruction_chars=10_000_000,
            max_agents=500,
            max_sub_agent_depth=50,
            max_skills=1_000,
            max_loop_iterations=500,
            allowed_file_extensions=frozenset(ALLOWED_EXTENSIONS),
            adapter_extensions=frozenset({".safetensors"}),
        )
        gen_constraints = adk_submission.GenerationConstraints(
            allowed_fields=None,
            max_output_tokens=adk_submission.NumericRange(1, 32768),
            thinking_budget=adk_submission.NumericRange(0, 32768),
            defaults={
                "max_output_tokens": 16384,
                "thinking_config": {"thinking_budget": 4096},
            },
        )

    return adk_submission, (limits, gen_constraints), used_stubs


def _walk_compiled_agents(root_agent: Any, role: str = "root") -> list[dict[str, Any]]:
    """Collect metadata from compiled agent hierarchy (root + AgentTools + sub_agents)."""
    nodes: list[dict[str, Any]] = []
    visited: set[int] = set()

    def _visit(ag: Any, node_role: str, skip_sum: bool | None = None) -> None:
        if ag is None or id(ag) in visited:
            return
        visited.add(id(ag))

        raw_tools = getattr(ag, "tools", None) or []
        plain_tools: list[str] = []
        agent_tools: list[tuple[Any, bool]] = []
        for t in raw_tools:
            if getattr(t, "agent", None) is not None:
                agent_tools.append((t.agent, bool(getattr(t, "skip_summarization", False))))
            elif callable(t) and hasattr(t, "__name__"):
                plain_tools.append(str(t.__name__))
            elif getattr(t, "name", None):
                plain_tools.append(str(t.name))

        instruction = str(getattr(ag, "instruction", "") or "")
        gen_cfg = getattr(ag, "generate_content_config", None)
        t_cfg = getattr(gen_cfg, "thinking_config", None) if gen_cfg is not None else None
        if isinstance(t_cfg, dict):
            tb = t_cfg.get("thinking_budget")
            inc_t = t_cfg.get("include_thoughts")
        else:
            tb = getattr(t_cfg, "thinking_budget", None) if t_cfg is not None else None
            inc_t = getattr(t_cfg, "include_thoughts", None) if t_cfg is not None else None

        nodes.append(
            {
                "name": str(getattr(ag, "name", "")),
                "role": node_role,
                "skip_summarization": skip_sum,
                "output_key": getattr(ag, "output_key", None),
                "disallow_transfer_to_parent": getattr(ag, "disallow_transfer_to_parent", None),
                "disallow_transfer_to_peers": getattr(ag, "disallow_transfer_to_peers", None),
                "tools": plain_tools,
                "agent_tool_count": len(agent_tools),
                "instruction": instruction,
                "instruction_bytes": len(instruction.encode("utf-8")),
                "instruction_chars": len(instruction),
                "placeholders": extract_adk_state_placeholders(instruction),
                "temperature": getattr(gen_cfg, "temperature", None) if gen_cfg else None,
                "top_p": getattr(gen_cfg, "top_p", None) if gen_cfg else None,
                "top_k": getattr(gen_cfg, "top_k", None) if gen_cfg else None,
                "max_output_tokens": getattr(gen_cfg, "max_output_tokens", None) if gen_cfg else None,
                "thinking_budget": tb,
                "include_thoughts": inc_t,
            }
        )

        for child_ag, child_skip in agent_tools:
            _visit(child_ag, f"agent_tool:{getattr(child_ag, 'name', 'child')}", child_skip)

        for sub_ag in getattr(ag, "sub_agents", None) or []:
            _visit(sub_ag, f"sub_agent:{getattr(sub_ag, 'name', 'sub')}", None)

    _visit(root_agent, role)
    return nodes


def validate_zip_container(zip_path: Path) -> list[str]:
    """Check raw zip structure before extraction."""
    errors: list[str] = []
    if not zip_path.is_file():
        return [f"Zip archive not found: {zip_path}"]

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            errors.append(f"Corrupt CRC inside zip member: {bad_member}")

        infos = zf.infolist()
        total_unpacked = sum(i.file_size for i in infos)
        if total_unpacked >= MAX_TOTAL_SIZE_BYTES:
            errors.append(f"Zip unpacked size {total_unpacked:,} >= 3 GiB limit")

        root_names: list[str] = []
        for info in infos:
            if info.is_dir():
                continue
            # Detect symlinks stored inside zip (Unix mode 0o120000 in external_attr >> 16)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                errors.append(f"Symlink member forbidden in zip: {info.filename}")
            p = Path(info.filename)
            if p.is_absolute() or ".." in p.parts or "\0" in info.filename:
                errors.append(f"Unsafe zip member path: {info.filename}")
            if p.name.startswith("."):
                errors.append(f"Hidden dotfile detected in zip (e.g. .DS_Store): {info.filename}")
            if p.suffix.lower() not in ALLOWED_EXTENSIONS:
                errors.append(f"Disallowed extension in zip: {info.filename}")
            if len(p.parts) == 1 and p.name in {"agent.yaml", "root_agent.yaml", "agent.yml", "root_agent.yml"}:
                root_names.append(p.name)

        if not root_names:
            errors.append("Zip missing top-level agent.yaml / root_agent.yaml")
        elif len(root_names) > 1:
            errors.append(f"Multiple root configs at zip top-level: {root_names}")

    return errors


def validate_bundle(
    bundle_path: Path,
    *,
    is_zip: bool = False,
    adk_pkg_dir: str | None = None,
    strict_v37_policy: bool = True,
    require_eval_config: bool = True,
    mean_seconds: float | None = None,
    w015_seconds: float | None = None,
    allow_graph_tools: bool = False,
) -> dict[str, Any]:
    """Run full static + compiler + runtime-safety validation on a submission."""
    errors: list[str] = []
    warnings: list[str] = []

    adk_submission, (limits, gen_constraints), used_stubs = _load_competition_libs(adk_pkg_dir)

    tmp_ctx = None
    target_dir = bundle_path
    if is_zip:
        zip_errors = validate_zip_container(bundle_path)
        errors.extend(zip_errors)
        if zip_errors:
            return {"valid": False, "errors": errors, "warnings": warnings, "used_stubs": used_stubs}
        tmp_ctx = tempfile.TemporaryDirectory()
        with zipfile.ZipFile(bundle_path, "r") as zf:
            zf.extractall(tmp_ctx.name)
        target_dir = Path(tmp_ctx.name)

    try:
        # Reject dotfiles like .DS_Store or stray __pycache__ inside bundle directory
        for p in sorted(target_dir.rglob("*")):
            rel = p.relative_to(target_dir)
            if p.is_symlink():
                errors.append(f"Forbidden symlink: {rel}")
            if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
                errors.append(f"Hidden/cache entry must not ship in bundle: {rel}")

        # 1. Directory structure check
        sub_dir = adk_submission.validate_directory(target_dir, limits=limits)

        # 2. Declared models check
        declared_raw = adk_submission.discover_declared_models(target_dir)
        declared_norm = {_normalize_model_name(m) for m in declared_raw}
        if len(declared_norm) != 1:
            errors.append(f"Expected exactly 1 unique model, found {len(declared_norm)}: {sorted(declared_norm)}")
        elif not any(m in PERMITTED_MODELS for m in declared_norm):
            warnings.append(f"Declared model {declared_norm} is outside known Gemma-4 registry: {sorted(PERMITTED_MODELS)}")

        # 3. Adapter discovery & cross-check
        adapter_manifest = adk_submission.discover_adapters(target_dir, adapter_extensions={".safetensors"})
        adapter_map = getattr(adapter_manifest, "adapters", {}) or {}
        for name, info in adapter_map.items():
            if getattr(info, "rank", None) and info.rank > 128:
                warnings.append(f"Adapter '{name}' LoRA rank {info.rank} exceeds default vLLM max_lora_rank=128")

        # Scan all YAML files for declared adapter: names
        for yp in sub_dir.yaml_files:
            raw_y = adk_submission.yaml_loader.load_yaml(yp, sub_dir.root_dir, limits=limits)
            if isinstance(raw_y, dict) and raw_y.get("adapter"):
                req_adapter = str(raw_y["adapter"])
                if req_adapter not in adapter_map:
                    errors.append(f"{yp.relative_to(target_dir)} references missing adapter '{req_adapter}'")

        # 4. Skills check
        skill_manifest = adk_submission.discover_skills(target_dir, limits=limits)
        skill_count = len(getattr(skill_manifest, "skills", {}) or {})
        if strict_v37_policy and skill_count > 0:
            warnings.append(f"Found {skill_count} skill(s); empirical screening showed ADK skills add latency/regression risk")

        # 5. Build tool & model registries mirroring swegemma evaluator
        tools_reg = adk_submission.ToolRegistry()
        for tname in ALL_OFFICIAL_TOOLS:
            def _make_stub_tool(tn: str):
                def _stub_fn(**kwargs: Any) -> dict[str, Any]:
                    return {"tool": tn}
                _stub_fn.__name__ = tn
                return _stub_fn
            tools_reg.register(tname, _make_stub_tool(tname))

        models_reg = adk_submission.ModelRegistry()
        from google.adk.models.lite_llm import LiteLlm  # type: ignore

        for raw_m in declared_raw | declared_norm | PERMITTED_MODELS:
            models_reg.register(raw_m, LiteLlm(model=f"openai/{_normalize_model_name(raw_m)}"))

        # 6. Full recursive compile_submission
        compiled_root = adk_submission.compile_submission(
            submission_dir=target_dir,
            tool_registry=tools_reg,
            model_registry=models_reg,
            limits=limits,
            generation_constraints=gen_constraints,
            adapter_manifest=adapter_manifest,
        )

        # 7. Audit compiled agent tree & template safety
        agent_nodes = _walk_compiled_agents(compiled_root)
        state_outputs = {n["output_key"] for n in agent_nodes if n.get("output_key")}
        # Keys always vs conditionally set by swegemma/harness/agent_runner.py L676-681
        always_session_keys = {"problem_description"}
        conditional_session_keys = {"hints"}

        for node in agent_nodes:
            n_name = node["name"]
            role = node["role"]

            # Skip summarization MUST be False for AgentTools so caller receives result back cleanly
            if role.startswith("agent_tool:") and node["skip_summarization"] is not False:
                errors.append(f"{role}: skip_summarization must be false (got {node['skip_summarization']})")

            # Child AgentTool isolation transfers check
            if role.startswith("agent_tool:"):
                if not node["disallow_transfer_to_parent"] or not node["disallow_transfer_to_peers"]:
                    warnings.append(f"{role}: recommend disallow_transfer_to_parent: true & disallow_transfer_to_peers: true")

            # Check graph tools
            bad_graph = [t for t in node["tools"] if t in GRAPH_SWEGEMMA_TOOLS]
            if bad_graph and not allow_graph_tools:
                errors.append(f"Agent '{n_name}' declares unrewarding/compaction-heavy graph tools: {bad_graph}")

            # Check raw Gemma delimiters in prompt
            for delim in _RAW_GEMMA_DELIMS:
                if delim in node["instruction"]:
                    errors.append(f"Agent '{n_name}' instruction contains raw Gemma delimiter token {delim!r}")

            # Check ADK session state placeholder regex
            for ph in node["placeholders"]:
                if ph["kind"] == "artifact":
                    errors.append(f"Agent '{n_name}' uses ADK artifact template {ph['raw']!r} (no artifacts exist at runtime)")
                    continue
                key = ph["name"]
                if key in always_session_keys or key in state_outputs:
                    continue
                if key in conditional_session_keys:
                    if not ph["optional"]:
                        errors.append(
                            f"Agent '{n_name}' uses non-optional {{{key}}} instead of {{{key}?}} "
                            "(swegemma omits session_state['hints'] when hints_text is empty -> KeyError!)"
                        )
                    if role == "root":
                        warnings.append(f"Root agent duplicates {{{key}?}} in system instruction (already in initial prompt)")
                    continue
                errors.append(f"Agent '{n_name}' contains undeclared ADK state placeholder {ph['raw']!r} (causes runtime KeyError!)")

            # Strict root/locator zero-brace check
            if strict_v37_policy and role in {"root", "agent_tool:locator"} and node["placeholders"]:
                errors.append(f"Agent '{n_name}' must have zero ADK state placeholders, found {node['placeholders']}")

            # Check output token headroom & thinking config
            mot = node["max_output_tokens"] or 16384
            tb = node["thinking_budget"] if node["thinking_budget"] is not None else 4096
            headroom = mot - tb
            if headroom < 2048:
                errors.append(f"Agent '{n_name}' output headroom too tight: max_output_tokens={mot} - thinking_budget={tb} = {headroom}")
            elif role == "root" and headroom < 4096:
                warnings.append(f"Root agent headroom ({headroom}) < 4096 tokens")
            if tb > 0 and node["include_thoughts"] is False:
                warnings.append(f"Agent '{n_name}' has thinking_budget={tb} but include_thoughts=false")

            # Prompt bytes & 14,336-token compaction safety check on root
            if role == "root" and node["instruction_bytes"] > 7500:
                warnings.append(f"Root instruction {node['instruction_bytes']} B > 7,500 B compact ceiling")

        # 8. Check eval_config.yaml + global 12h wall-clock arithmetic
        eval_cfg_path = target_dir / "eval_config.yaml"
        if not eval_cfg_path.is_file():
            eval_cfg_path = target_dir / "eval_config.yml"
        eval_cfg: dict[str, Any] = {}
        if not eval_cfg_path.is_file():
            if require_eval_config:
                errors.append("Missing eval_config.yaml")
        else:
            raw_ec = yaml.safe_load(eval_cfg_path.read_text(encoding="utf-8")) or {}
            eval_cfg = raw_ec.get("evaluation", raw_ec) if isinstance(raw_ec, dict) else {}
            if not isinstance(eval_cfg, dict):
                errors.append("eval_config.yaml must decode to a mapping")
                eval_cfg = {}
            else:
                t_sec = eval_cfg.get("timeout_seconds")
                m_calls = eval_cfg.get("max_tool_calls")
                m_min = eval_cfg.get("max_time_minutes")
                m_turns = eval_cfg.get("max_turns", eval_cfg.get("max_llm_calls"))
                if t_sec is None or int(t_sec) > 300 or int(t_sec) <= 0:
                    errors.append(f"timeout_seconds={t_sec!r} should be in (0, 300]")
                if m_calls is None or int(m_calls) < 20:
                    warnings.append(f"max_tool_calls={m_calls!r} < 20 disables budget_warning & starves edits")
                if m_min is None or float(m_min) > 8.0 or float(m_min) <= 0:
                    errors.append(f"max_time_minutes={m_min!r} must be in (0, 8.0] for 12h private-split survival")
                has_agent_tools = any(n["role"].startswith("agent_tool:") for n in agent_nodes)
                if has_agent_tools and (m_turns is None or int(m_turns) < 60):
                    warnings.append(f"Multi-agent bundle has max_turns={m_turns!r}; recommend >= 60 (shared with child turns)")

        if mean_seconds is not None:
            proj_120_h = (120.0 * mean_seconds + 900.0) / 3600.0
            if proj_120_h >= 11.5:
                errors.append(f"120-task mean projection {proj_120_h:.2f}h >= 11.5h safety limit!")
        if w015_seconds is not None:
            proj_w015_h = (120.0 * w015_seconds + 900.0) / 3600.0
            if proj_w015_h >= 11.5:
                errors.append(f"120-task w(0.15) projection {proj_w015_h:.2f}h >= 11.5h OOD cutoff risk!")
            elif proj_w015_h > 11.0:
                warnings.append(f"120-task w(0.15) projection {proj_w015_h:.2f}h > 11.0h target reserve")

        return {
            "valid": len(errors) == 0,
            "errors": errors,
            "warnings": warnings,
            "used_stubs": used_stubs,
            "bundle_path": str(bundle_path),
            "file_count": len(sub_dir.all_files),
            "total_bytes": sum(p.stat().st_size for p in sub_dir.all_files),
            "models": sorted(declared_norm),
            "adapters": sorted(adapter_map.keys()),
            "skills": skill_count,
            "eval_config": eval_cfg,
            "agents": [{k: v for k, v in n.items() if k != "instruction"} for n in agent_nodes],
        }
    except Exception as exc:
        errors.append(f"adk_submission compilation failed ({type(exc).__name__}): {exc}")
        return {"valid": False, "errors": errors, "warnings": warnings, "used_stubs": used_stubs}
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate Gemma 4 Developer Agent bundle or zip archive.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--bundle", type=str, help="Path to unpacked submission directory")
    group.add_argument("--zip", type=str, help="Path to submission zip archive")
    parser.add_argument("--adk-pkg-dir", type=str, default=None, help="Path containing extracted adk_submission package")
    parser.add_argument("--mean-seconds", type=float, default=None, help="Measured mean task wall time (checks N=120 < 11.5h)")
    parser.add_argument("--w015-seconds", type=float, default=None, help="Measured w(0.15) wall time (checks N=120 <= 11.0h)")
    parser.add_argument("--allow-graph-tools", action="store_true", help="Do not fail on declared code-graph tools")
    parser.add_argument("--non-strict", action="store_true", help="Relax v37 zero-brace strict policy to warnings")
    parser.add_argument("--json", action="store_true", help="Emit JSON report")
    args = parser.parse_args()

    target = Path(args.zip if args.zip else args.bundle)
    report = validate_bundle(
        target,
        is_zip=bool(args.zip),
        adk_pkg_dir=args.adk_pkg_dir,
        strict_v37_policy=not args.non_strict,
        mean_seconds=args.mean_seconds,
        w015_seconds=args.w015_seconds,
        allow_graph_tools=args.allow_graph_tools,
    )

    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        mode = "CPU DRY-RUN (google.adk stubs)" if report.get("used_stubs") else "NATIVE adk_submission + google.adk"
        print(f"=== Submission Validation Report ({mode}) ===")
        print(f"Target       : {target}")
        if "file_count" in report:
            print(f"Files / Size : {report['file_count']} files, {report['total_bytes']:,} bytes")
            print(f"Model(s)     : {report['models']} | Adapters: {report['adapters']} | Skills: {report['skills']}")
            print(f"eval_config  : {report['eval_config']}")
            if report.get("eval_config", {}).get("max_time_minutes"):
                max_h = (120 * float(report["eval_config"]["max_time_minutes"]) * 60 + 900) / 3600
                print(f"120-task ceiling (@ max_time_minutes + 15m overhead): {max_h:.2f}h")
            print("Compiled Agents:")
            for ag in report.get("agents", []):
                tb = ag["thinking_budget"]
                mot = ag["max_output_tokens"]
                hr = (mot - tb) if (mot is not None and tb is not None) else "?"
                print(
                    f"  - [{ag['role']}] {ag['name']} | {ag['instruction_bytes']} B | "
                    f"tools={ag['tools']} (+{ag['agent_tool_count']} agent_tools) | "
                    f"T={ag['temperature']}, top_p={ag['top_p']}, top_k={ag['top_k']}, "
                    f"mot={mot}, tb={tb} (headroom={hr}), inc_t={ag['include_thoughts']}, "
                    f"placeholders={len(ag['placeholders'])}"
                )
        for w in report.get("warnings", []):
            print(f"  WARN: {w}")
        for e in report.get("errors", []):
            print(f"  FAIL: {e}")
        print(f"Result       : {'PASS' if report['valid'] else 'FAIL'}")

    sys.exit(0 if report.get("valid") else 1)


if __name__ == "__main__":
    main()
