#!/usr/bin/env python3
"""
run_local_benchmark.py - Offline Paired Benchmark & Recursive ADK Agent Validator.
Competition: Google Gemma 4 Developer Agent

Supports:
  1. Recursive CPU dry-run validation of single- and multi-agent bundles (AgentTool /
     sub_agents) via adk_submission + compile_submission + mechanistic safety audit.
  2. Live paired head-to-head GPU evaluation via swegemma Evaluator + vLLM, reading each
     bundle's own eval_config.yaml, discovering adapters across BOTH bundles, computing
     exact McNemar p-values, F1 empty-patch / cap rates, and the OOD success-reweighted
     w(0.15) N=120 12.0h wall-clock projection gate.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import math
import os
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

# Allow clean sibling import whether invoked as `python3 scripts/run_local_benchmark.py` or module
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from validate_submission import validate_bundle  # noqa: E402

# 40 verified E_fix4 discriminating public tasks (gold=PASS, empty=FAIL in competition sandbox),
# stratified across fastapi, rich, and requests.
CAMPAIGN_40_TASKS = [
    "fastapi_12942", "fastapi_14246", "fastapi_14262", "fastapi_14266",
    "fastapi_14301", "fastapi_14306", "fastapi_14448", "fastapi_14455",
    "fastapi_14485", "fastapi_14487", "fastapi_14492", "fastapi_14512",
    "fastapi_14794", "fastapi_15023", "fastapi_15280", "fastapi_15588",
    "fastapi_15589", "fastapi_15661", "fastapi_5077",  "fastapi_9425",
    "fastapi_9753",
    "requests_6644", "requests_7315",
    "rich_2943", "rich_3052", "rich_3067", "rich_3105", "rich_3278",
    "rich_3454", "rich_3470", "rich_3480", "rich_3506", "rich_3518",
    "rich_3521", "rich_3718", "rich_3777", "rich_3905", "rich_3935",
    "rich_4075", "rich_4076",
]

# Fast 20-task discriminating smoke preset: mixes single-file, multi-file (fastapi_15280,
# rich_3777), opaque terse issues, and long issues across all 3 discriminating repos.
SOUND_20_TASKS = [
    "fastapi_14492", "fastapi_14301", "fastapi_15280", "fastapi_15588",
    "fastapi_15589", "fastapi_15661", "fastapi_5077",  "fastapi_12942",
    "fastapi_14262", "fastapi_9753",
    "requests_6644", "requests_7315",
    "rich_3052", "rich_3105", "rich_3278", "rich_3454",
    "rich_3777", "rich_3905", "rich_3935", "rich_4075",
]

# All 24 non-discriminating public tasks in competition sandbox E_fix4
# (either gold patch fails or empty patch passes). Filtered automatically on public presets.
NON_DISCRIMINATING_PUBLIC_TASKS = {
    "fastapi_14077", "fastapi_14186", "fastapi_14851", "fastapi_15745",
    "fastapi_15763", "fastapi_15785", "httpx_3672",    "requests_6589",
    "requests_6592", "requests_6629", "requests_6757", "requests_7328",
    "requests_7433", "requests_7502", "requests_7505", "rich_3064",
    "rich_3130",     "rich_3296",     "rich_3469",     "rich_3472",
    "rich_3486",     "rich_3782",     "rich_4070",     "rich_4079",
}


def setup_offline_environment() -> None:
    """Configure environment variables for clean inference and logging."""
    os.environ["TRANSFORMERS_NO_TF"] = "1"
    os.environ["TRANSFORMERS_NO_FLAX"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["VLLM_NO_USAGE_STATS"] = "1"
    os.environ["VLLM_WORKER_MULTIPROC_METHOD"] = "spawn"
    os.environ["NCCL_DEBUG"] = "WARN"
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ["LITELLM_TELEMETRY"] = "False"
    os.environ["LITELLM_LOG"] = "WARNING"
    os.environ["OPENAI_API_KEY"] = os.environ.get("OPENAI_API_KEY", "EMPTY")
    os.environ["LOCAL_API_KEY"] = os.environ.get("LOCAL_API_KEY", "EMPTY")
    os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
    os.environ["OTEL_SDK_DISABLED"] = "true"
    os.environ["OTEL_PYTHON_DISABLED"] = "true"

    for name in ("LiteLLM", "LiteLLM Router", "LiteLLM Proxy", "litellm", "httpx", "httpcore", "openai", "urllib3"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.WARNING)
        if "litellm" in name.lower():
            lg.propagate = False
            lg.handlers.clear()


def resolve_path(candidates: List[Path]) -> Optional[Path]:
    """Return the first candidate path that exists."""
    for p in candidates:
        if p.exists():
            return p
    return None


def load_eval_config(adir: Path) -> Dict[str, Any]:
    """Read bundle's own eval_config.yaml matching the real Kaggle scorer."""
    for cand in ("eval_config.yaml", "eval_config.yml"):
        p = adir / cand
        if p.is_file():
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            ec = raw.get("evaluation", raw)
            if isinstance(ec, dict):
                return {
                    "timeout_seconds": int(ec.get("timeout_seconds", 300)),
                    "max_tool_calls": int(ec.get("max_tool_calls", 100)),
                    "max_time_minutes": float(ec.get("max_time_minutes", 60.0)),
                    "max_turns": int(ec["max_turns"]) if ec.get("max_turns") is not None else (
                        int(ec["max_llm_calls"]) if ec.get("max_llm_calls") is not None else None
                    ),
                }
    return {"timeout_seconds": 300, "max_tool_calls": 100, "max_time_minutes": 60.0, "max_turns": None}


def load_benchmark_tasks(
    tasks_path: Path,
    preset: str = "campaign40",
    task_ids: Optional[List[str]] = None,
    max_tasks: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Loads discriminating public tasks or external OOD tasks from JSONL."""
    if not tasks_path.exists():
        raise FileNotFoundError(f"tasks.jsonl not found at: {tasks_path}")

    with open(tasks_path, "r", encoding="utf-8") as f:
        all_rows = [json.loads(line) for line in f if line.strip()]

    by_id = {r.get("instance_id"): r for r in all_rows}

    if task_ids:
        selected = [by_id[tid] for tid in task_ids if tid in by_id]
    elif preset == "sound20":
        selected = [by_id[tid] for tid in SOUND_20_TASKS if tid in by_id]
    elif preset == "campaign40":
        selected = [by_id[tid] for tid in CAMPAIGN_40_TASKS if tid in by_id]
    elif preset == "all_sound":
        selected = [r for r in all_rows if r.get("instance_id") not in NON_DISCRIMINATING_PUBLIC_TASKS]
    elif preset == "external":
        selected = all_rows
    else:
        raise ValueError(f"Unknown preset: {preset}")

    if max_tasks is not None and max_tasks > 0:
        selected = selected[:max_tasks]
    return selected


def paired_binomial_test(wins_b: int, wins_a: int) -> float:
    """Exact two-sided binomial p-value on discordant pairs (McNemar sign test)."""
    n = wins_b + wins_a
    if n == 0:
        return 1.0
    k = min(wins_b, wins_a)
    p_val = sum(math.comb(n, i) for i in range(k + 1)) * (0.5 ** n)
    return min(1.0, 2.0 * p_val)


def compute_arm_summary(rows: List[Dict[str, Any]], arm_suffix: str, max_tool_calls: int) -> Dict[str, Any]:
    """Computes resolve rate, wall stats, w(0.15), N=120 projection, cap rates, and empty patches."""
    n = len(rows)
    if n == 0:
        return {}
    res_vals = [bool(r[f"resolved_{arm_suffix}"]) for r in rows]
    walls = sorted(float(r[f"time_{arm_suffix}"]) for r in rows)
    resolved_walls = [float(r[f"time_{arm_suffix}"]) for r in rows if r[f"resolved_{arm_suffix}"]]
    unresolved_walls = [float(r[f"time_{arm_suffix}"]) for r in rows if not r[f"resolved_{arm_suffix}"]]

    mean_wall = statistics.mean(walls)
    p95_wall = walls[int(0.95 * (n - 1))]
    mean_res_w = statistics.mean(resolved_walls) if resolved_walls else mean_wall
    mean_unres_w = statistics.mean(unresolved_walls) if unresolved_walls else mean_wall
    w_015 = 0.15 * mean_res_w + 0.85 * mean_unres_w

    proj_unweighted_120_h = (120.0 * mean_wall + 900.0) / 3600.0
    proj_w015_120_h = (120.0 * w_015 + 900.0) / 3600.0

    empty_count = sum(1 for r in rows if int(r.get(f"patch_len_{arm_suffix}", 0)) == 0)
    call_cap_count = sum(1 for r in rows if int(r.get(f"tools_{arm_suffix}", 0)) >= max_tool_calls)
    timeout_count = sum(1 for r in rows if "timeout" in str(r.get(f"error_{arm_suffix}", "")).lower())

    return {
        "n": n,
        "resolved": sum(res_vals),
        "resolve_rate": sum(res_vals) / n,
        "mean_wall_s": mean_wall,
        "p95_wall_s": p95_wall,
        "mean_resolved_wall_s": mean_res_w,
        "mean_unresolved_wall_s": mean_unres_w,
        "w_015_s": w_015,
        "proj_120_unweighted_h": proj_unweighted_120_h,
        "proj_120_w015_h": proj_w015_120_h,
        "empty_patch_count": empty_count,
        "call_cap_count": call_cap_count,
        "timeout_count": timeout_count,
    }


def audit_agent_directory(adir: Path) -> Dict[str, Any]:
    """Recursive multi-agent static + compiler + mechanistic audit for an ADK bundle."""
    val_report = validate_bundle(adir, is_zip=False, strict_v37_policy=False, require_eval_config=False)
    ec = load_eval_config(adir)

    agents = val_report.get("agents", [])
    root_node = next((a for a in agents if a["role"] == "root"), None)
    root_bytes = root_node["instruction_bytes"] if root_node else 0
    est_prompt_tokens = int(root_bytes / 3.8)
    est_12_turn_tokens = est_prompt_tokens + 12 * 380

    # Aggregate raw text of root prompt for behavioral guard checks
    root_yaml_path = adir / "agent.yaml"
    root_instr_text = ""
    if root_yaml_path.is_file():
        raw_root = yaml.load(root_yaml_path.read_text(encoding="utf-8"), Loader=_SafeIncludeProbeLoader(adir))
        if isinstance(raw_root, dict) and isinstance(raw_root.get("instruction"), str):
            root_instr_text = raw_root["instruction"]

    root_lower = root_instr_text.lower()
    checks = {
        "adk_compile_valid": bool(val_report.get("valid")),
        "single_model": len(val_report.get("models", [])) == 1,
        "zero_skills": val_report.get("skills", 0) == 0,
        "zero_graph_tools": all(
            not any(t in ("search_similar_code", "get_code_neighbors", "get_code_subgraph") for t in a.get("tools", []))
            for a in agents
        ),
        "root_compact_lt7500B": 0 < root_bytes < 7500,
        "compaction_margin_12t": est_12_turn_tokens < 14336,
        "all_agent_tools_skip_sum_false": all(
            a["skip_summarization"] is False for a in agents if str(a["role"]).startswith("agent_tool:")
        ),
        "all_agents_headroom_ge2560": all(
            ((a["max_output_tokens"] or 16384) - (a["thinking_budget"] or 4096)) >= 2560
            for a in agents
        ),
        "all_agents_gemma_sampling": all(
            (a["temperature"] == 1.0 and a["top_p"] == 0.95 and a["top_k"] == 64) or (a["temperature"] == 0.2)
            for a in agents
        ),
        "eval_time_le_8m": ec["max_time_minutes"] <= 8.0,
        "eval_calls_ge_20": ec["max_tool_calls"] >= 20,
        "has_heredoc_fallback": "python3 - << 'eof'" in root_lower or "heredoc" in root_lower,
        "has_exit_code_guard": "exit $rc" in root_lower and "rc=$?" in root_lower,
        "has_git_status_hygiene": "git status --short" in root_lower,
        "has_module_pytest": "python3 -m pytest" in root_lower or "python -m pytest" in root_lower,
        "no_state_prefix_tax": "[call " not in root_lower,
    }

    return {
        "dir": str(adir),
        "valid": bool(val_report.get("valid")),
        "errors": val_report.get("errors", []),
        "warnings": val_report.get("warnings", []),
        "agent_count": len(agents),
        "agents": agents,
        "root_bytes": root_bytes,
        "root_sha256": hashlib.sha256(root_instr_text.encode("utf-8")).hexdigest()[:12] if root_instr_text else "n/a",
        "est_12_turn_tokens": est_12_turn_tokens,
        "eval_config": ec,
        "checks": checks,
        "checks_passed": sum(checks.values()),
        "checks_total": len(checks),
        "checks_failed": [k for k, v in checks.items() if not v],
    }


def _SafeIncludeProbeLoader(root_dir: Path) -> type[yaml.SafeLoader]:
    class ProbeLoader(yaml.SafeLoader):
        pass

    def _inc(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> Any:
        target = (root_dir / str(node.value)).resolve()
        if not target.is_file() or not target.is_relative_to(root_dir.resolve()):
            return ""
        if target.suffix.lower() in {".md", ".txt"}:
            return target.read_text(encoding="utf-8")
        return yaml.load(target.read_text(encoding="utf-8"), Loader=_SafeIncludeProbeLoader(target.parent))

    ProbeLoader.add_constructor("!include", _inc)
    return ProbeLoader


def run_dry_run_validation(agent_a_dir: Path, agent_b_dir: Path, tasks: List[Dict[str, Any]]) -> bool:
    """Runs recursive ADK dry-run + mechanistic comparison without GPU."""
    print("=" * 80)
    print("RUNNING RECURSIVE ADK STATIC VALIDATION & CURATED BENCHMARK DRY-RUN")
    print("=" * 80)

    all_ok = True
    for label, adir in [("Agent A (Baseline)", agent_a_dir), ("Agent B (Candidate)", agent_b_dir)]:
        print(f"\nAuditing {label}: {adir.name} ({adir})")
        if not adir.exists():
            print(f"  [ERROR] {adir} does not exist!")
            all_ok = False
            continue
        rep = audit_agent_directory(adir)
        if not rep["valid"]:
            all_ok = False
        ec = rep["eval_config"]
        max_h = (120 * ec["max_time_minutes"] * 60 + 900) / 3600
        print(f"  • ADK Compile Check     : {'PASS' if rep['valid'] else 'FAIL'} ({rep['agent_count']} agent node(s))")
        print(f"  • Root Prompt Size      : {rep['root_bytes']} bytes (SHA-256: {rep['root_sha256']}) | ~{rep['est_12_turn_tokens']} tok @ 12t")
        print(f"  • eval_config           : calls={ec['max_tool_calls']}, min={ec['max_time_minutes']}, timeout={ec['timeout_seconds']}s, turns={ec['max_turns']} (worst N=120: {max_h:.2f}h)")
        for ag in rep["agents"]:
            hr = (ag["max_output_tokens"] or 16384) - (ag["thinking_budget"] or 4096)
            print(
                f"    - [{ag['role']}] {ag['name']}: {ag['instruction_bytes']} B | "
                f"tools={ag['tools']} (+{ag['agent_tool_count']} agent_tools) | "
                f"T={ag['temperature']}, top_k={ag['top_k']}, mot={ag['max_output_tokens']}, tb={ag['thinking_budget']} (headroom={hr}), "
                f"placeholders={len(ag['placeholders'])}"
            )
        if rep["errors"]:
            for err in rep["errors"]:
                print(f"    ❌ ERROR: {err}")
        if rep["warnings"]:
            for warn in rep["warnings"]:
                print(f"    ⚠️ WARN : {warn}")
        failed_note = f" | failed={rep['checks_failed']}" if rep["checks_failed"] else " (ALL PASS)"
        print(f"  • Mechanistic Checklist : {rep['checks_passed']}/{rep['checks_total']}{failed_note}")

    multi_file = 0
    long_ps = 0
    for t in tasks:
        patch = t.get("patch", "")
        if len([l for l in patch.splitlines() if l.startswith("--- a/")]) > 1:
            multi_file += 1
        if len(t.get("problem_statement", "")) >= 1000:
            long_ps += 1

    print(f"\nLoaded {len(tasks)} benchmark tasks (multi-file={multi_file}, long>=1000c={long_ps}):")
    for idx, t in enumerate(tasks, start=1):
        patch = t.get("patch", "")
        files = [l for l in patch.splitlines() if l.startswith("--- a/")]
        added = [l for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++")]
        ps_len = len(t.get("problem_statement", ""))
        print(f"  [{idx:02d}] {t['instance_id']:<15} ({t['repo']:<16}): {len(files)} files, {len(added):>3} +lines, ps={ps_len} chars")

    print("\nDry-run validation completed.")
    return all_ok


def main() -> None:
    parser = argparse.ArgumentParser(description="SWE-Gemma Local Paired Benchmark & Recursive ADK Validator")
    parser.add_argument("--agent-a", type=str, default="agent_v35", help="Baseline agent directory (default: agent_v35)")
    parser.add_argument("--agent-b", type=str, default="agent_v37", help="Candidate agent directory (default: agent_v37)")
    parser.add_argument("--preset", type=str, default="campaign40", choices=["sound20", "campaign40", "all_sound", "external"], help="Task selection preset")
    parser.add_argument("--tasks-file", type=str, default=None, help="Path to tasks JSONL file")
    parser.add_argument("--snapshots-dir", type=str, default=None, help="Path to snapshots directory")
    parser.add_argument("--wheels-dir", type=str, default=None, help="Path to task wheels directory")
    parser.add_argument("--num-tasks", type=int, default=40, help="Maximum number of tasks (default: 40)")
    parser.add_argument("--task-ids", type=str, default=None, help="Comma-separated task IDs override")
    parser.add_argument("--model", type=str, default="gemma-4-31b-it-qat-w4a16-ct", help="Base model alias")
    parser.add_argument("--model-path", type=str, default=None, help="Local/Kaggle path to model weights")
    parser.add_argument("--api-base", type=str, default=None, help="Optional existing OpenAI/vLLM endpoint URL (skips local VllmServer startup)")
    parser.add_argument("--output-csv", type=str, default="benchmark_results.csv", help="Results CSV output")
    parser.add_argument("--results-dir", type=str, default="benchmark_runs", help="Directory for task logs & traces")
    parser.add_argument("--dry-run", action="store_true", help="Perform CPU offline validation without GPU/vLLM")

    args = parser.parse_args()
    setup_offline_environment()

    tasks_path = resolve_path([
        Path(args.tasks_file) if args.tasks_file else Path("tasks.jsonl"),
        Path("/kaggle/input/competitions/gemma-4-developer-agent/tasks.jsonl"),
        Path("tasks.jsonl"),
    ])

    agent_a_dir = Path(args.agent_a).resolve()
    agent_b_dir = Path(args.agent_b).resolve()

    task_ids = [t.strip() for t in args.task_ids.split(",") if t.strip()] if args.task_ids else None
    tasks = load_benchmark_tasks(
        tasks_path,
        preset=args.preset,
        task_ids=task_ids,
        max_tasks=args.num_tasks,
    ) if (tasks_path and tasks_path.exists()) else []

    if args.dry_run:
        ok = run_dry_run_validation(agent_a_dir, agent_b_dir, tasks)
        sys.exit(0 if ok else 1)

    try:
        import pandas as pd
        import torch
        import litellm
        from adk_submission import AdapterManifest, VllmConfig, VllmServer, discover_adapters, discover_declared_models
        from google.adk.agents.context_cache_config import ContextCacheConfig
        from google.adk.apps._configs import EventsCompactionConfig
        from google.adk.models.lite_llm import LiteLlm
        from adk_submission.registry import ModelRegistry
        from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS, EvalConfig, build_submission_limits
        from swegemma.evaluate import Evaluator
        from swegemma.models import load_tasks
    except ImportError as e:
        print(f"Competition/GPU libraries not installed in this environment ({e}).")
        print("Falling back to CPU dry-run validation mode.")
        ok = run_dry_run_validation(agent_a_dir, agent_b_dir, tasks)
        sys.exit(0 if ok else 1)

    litellm.drop_params = True

    if not run_dry_run_validation(agent_a_dir, agent_b_dir, tasks):
        print("❌ Pre-flight validation failed! Fix bundle errors before burning GPU time.")
        sys.exit(1)

    # Discover adapters across BOTH bundles cleanly
    ad_a = discover_adapters(str(agent_a_dir), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    ad_b = discover_adapters(str(agent_b_dir), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    combined_adapters = {}
    combined_adapters.update(getattr(ad_a, "adapters", {}) or {})
    combined_adapters.update(getattr(ad_b, "adapters", {}) or {})
    combined_manifest = AdapterManifest(adapters=combined_adapters)
    max_rank = max((getattr(i, "rank", None) or 0 for i in combined_adapters.values()), default=0)

    declared_models = sorted(
        set(discover_declared_models(agent_a_dir)) | set(discover_declared_models(agent_b_dir)) | {args.model}
    )

    server = None
    if args.api_base:
        models = ModelRegistry()
        llm = LiteLlm(model=f"openai/{args.model}", api_base=args.api_base, api_key=os.environ.get("LOCAL_API_KEY", "EMPTY"))
        for alias in declared_models:
            models.register(alias, llm)
        print(f"Using external inference endpoint: {args.api_base} (aliases={declared_models})")
    else:
        model_candidates = [Path(f"/kaggle/input/models/google/gemma-4/other/{args.model}/2")]
        if Path("/kaggle/input/models").exists():
            model_candidates.extend(sorted(Path("/kaggle/input/models").glob(f"**/{args.model}/**")))
        model_path = Path(args.model_path) if args.model_path else resolve_path(model_candidates)
        if not model_path or not model_path.exists():
            print(f"❌ Model directory not found for {args.model}. Pass --model-path or --api-base.")
            sys.exit(1)

        gpu_count = torch.cuda.device_count() if torch.cuda.is_available() else 1
        tp_size = 4 if gpu_count >= 4 else (2 if gpu_count >= 2 else 1)
        extra_args = (
            ("--hf-overrides", '{"architectures": ["Gemma4ForCausalLM"], "model_type": "gemma4"}')
            if "12b" in args.model.lower()
            else ()
        )
        vllm_cfg = VllmConfig(
            model=str(model_path),
            port=8000,
            host="127.0.0.1",
            tool_call_parser="gemma4",
            reasoning_parser="gemma4",
            max_model_len=32768,
            dtype="bfloat16" if (torch.cuda.is_available() and torch.cuda.is_bf16_supported()) else "auto",
            gpu_memory_utilization=0.90,
            enable_auto_tool_choice=True,
            enable_lora=bool(combined_adapters),
            max_loras=max(1, len(combined_adapters)),
            max_lora_rank=max(128, max_rank) if combined_adapters else 128,
            scheduler_reserve_full_isl=False,
            tensor_parallel_size=tp_size,
            startup_timeout=60 * 25,
            extra_args=list(extra_args),
        )
        server = VllmServer(vllm_cfg, adapter_manifest=combined_manifest if combined_adapters else None)
        server.start()
        models = server.create_model_registry(
            aliases=declared_models,
            model_prefix="openai/",
            api_key=os.environ.get("LOCAL_API_KEY", "EMPTY"),
        )

    data_root = tasks_path.parent
    snapshots_dir = Path(args.snapshots_dir) if args.snapshots_dir else (data_root / "snapshots")
    wheels_dir = Path(args.wheels_dir) if args.wheels_dir else (data_root / "wheels")
    results_root = Path(args.results_dir)
    results_root.mkdir(parents=True, exist_ok=True)

    limits, gen_constraints = build_submission_limits()
    ec_a = load_eval_config(agent_a_dir)
    ec_b = load_eval_config(agent_b_dir)

    def _build_eval(adir: Path, ec: Dict[str, Any], name: str, ad_man: AdapterManifest) -> Evaluator:
        return Evaluator(
            EvalConfig(
                tasks_path=tasks_path,
                snapshots_dir=snapshots_dir,
                results_dir=results_root / name,
                submission_dir=adir,
                models=models,
                sandbox="subprocess",
                timeout_seconds=ec["timeout_seconds"],
                verification_timeout_seconds=300,
                max_time_minutes=ec["max_time_minutes"],
                max_tool_calls=ec["max_tool_calls"],
                max_turns=ec["max_turns"],
                limits=limits,
                generation_constraints=gen_constraints,
                adapter_manifest=ad_man,
                context_cache_config=ContextCacheConfig(min_tokens=2048, ttl_seconds=1800, cache_intervals=10),
                events_compaction_config=EventsCompactionConfig(
                    compaction_interval=15,
                    overlap_size=2,
                    token_threshold=14336,
                    event_retention_size=5,
                ),
                wheels_dir=wheels_dir if wheels_dir.exists() else None,
                verbose=False,
            )
        )

    eval_a = _build_eval(agent_a_dir, ec_a, f"A_{agent_a_dir.name}", ad_a)
    eval_b = _build_eval(agent_b_dir, ec_b, f"B_{agent_b_dir.name}", ad_b)

    selected_ids = {t["instance_id"] for t in tasks}
    order_idx = {t["instance_id"]: i for i, t in enumerate(tasks)}
    task_objs = sorted(
        [t for t in load_tasks(tasks_path) if t.instance_id in selected_ids],
        key=lambda x: order_idx.get(x.instance_id, 999),
    )

    print("=" * 80)
    print(f"RUNNING SWE-GEMMA PAIRED BENCHMARK ({len(task_objs)} TASKS)")
    print(f"Agent A (Baseline) : {agent_a_dir.name} | {ec_a}")
    print(f"Agent B (Candidate): {agent_b_dir.name} | {ec_b}")
    print("=" * 80)

    rows: List[Dict[str, Any]] = []
    try:
        for idx, task in enumerate(task_objs, start=1):
            print(f"[{idx:02d}/{len(task_objs)}] {task.instance_id} ({task.repo})")
            res_a = asyncio.run(eval_a.evaluate_task(task=task, task_index=idx, total_tasks=len(task_objs)))
            res_b = asyncio.run(eval_b.evaluate_task(task=task, task_index=idx, total_tasks=len(task_objs)))
            patch_a = (res_a.agent_patch or "").strip()
            patch_b = (res_b.agent_patch or "").strip()

            row = {
                "instance_id": task.instance_id,
                "repo": task.repo,
                "resolved_a": bool(res_a.resolved),
                "resolved_b": bool(res_b.resolved),
                "exit_a": res_a.test_exit_code,
                "exit_b": res_b.test_exit_code,
                "tools_a": res_a.tool_calls or 0,
                "tools_b": res_b.tool_calls or 0,
                "llm_calls_a": res_a.total_llm_calls or 0,
                "llm_calls_b": res_b.total_llm_calls or 0,
                "time_a": round(float(res_a.duration_seconds), 2),
                "time_b": round(float(res_b.duration_seconds), 2),
                "patch_len_a": len(patch_a),
                "patch_len_b": len(patch_b),
                "error_a": res_a.error or "",
                "error_b": res_b.error or "",
            }
            rows.append(row)
            pd.DataFrame(rows).to_csv(args.output_csv, index=False)

            print(
                f"  A={('PASS' if row['resolved_a'] else 'FAIL')} ({row['tools_a']}c, {row['time_a']}s, patch={row['patch_len_a']}B) | "
                f"B={('PASS' if row['resolved_b'] else 'FAIL')} ({row['tools_b']}c, {row['time_b']}s, patch={row['patch_len_b']}B)"
            )
    finally:
        if server is not None and hasattr(server, "stop"):
            server.stop()

    if rows:
        sum_a = compute_arm_summary(rows, "a", ec_a["max_tool_calls"])
        sum_b = compute_arm_summary(rows, "b", ec_b["max_tool_calls"])
        wins_b = sum(1 for r in rows if r["resolved_b"] and not r["resolved_a"])
        wins_a = sum(1 for r in rows if r["resolved_a"] and not r["resolved_b"])
        p_val = paired_binomial_test(wins_b, wins_a)
        print("=" * 80)
        print(f"Agent A ({agent_a_dir.name}): {sum_a['resolved']}/{sum_a['n']} ({sum_a['resolve_rate']*100:.1f}%) | mean={sum_a['mean_wall_s']:.1f}s | w(0.15)={sum_a['w_015_s']:.1f}s -> N120={sum_a['proj_120_w015_h']:.2f}h | empty={sum_a['empty_patch_count']}")
        print(f"Agent B ({agent_b_dir.name}): {sum_b['resolved']}/{sum_b['n']} ({sum_b['resolve_rate']*100:.1f}%) | mean={sum_b['mean_wall_s']:.1f}s | w(0.15)={sum_b['w_015_s']:.1f}s -> N120={sum_b['proj_120_w015_h']:.2f}h | empty={sum_b['empty_patch_count']}")
        print(f"Discordant wins: B-only={wins_b}, A-only={wins_a} | McNemar exact p={p_val:.4f}")
        print(f"Saved results to {args.output_csv}")


if __name__ == "__main__":
    main()
