#!/usr/bin/env python3
"""
build_notebook.py - Generates local_eval_benchmark.ipynb for paired offline/GPU validation.
"""

from pathlib import Path
import ast
import nbformat as nbf


def main() -> None:
    nb = nbf.v4.new_notebook()
    nb.metadata = {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python", "version": "3.11"},
    }

    cells = []

    # Cell 0: Markdown overview
    cells.append(
        nbf.v4.new_markdown_cell(
            r"""# SWE-Gemma Paired Benchmark, Recursive ADK Preflight & 12h Wall-Clock Gate
### Google Gemma 4 Developer Agent Competition

This notebook evaluates **Candidate `agent_v37`** (Adaptive `AgentTool` Hub: `swe_hub` + isolated `locator` & `reviewer`, `max_time_minutes: 7`) side-by-side against **Baseline `agent_v35`** under exact competition harness semantics (`swegemma` + `adk_submission` + `EventsCompactionConfig`).

### Why This Protocol?
1. **No Public-LB Illusion**: On `N = 58` public tasks, identical files vary by up to 6 tasks across draws ($\sigma \approx 1.6\text{--}3$ tasks).
2. **Discriminating-Only Public + External OOD Tasks**: Automatically excludes the 24 non-discriminating `E_fix4` public tasks (broken gold or empty-pass) and supports attached external OOD task sets (e.g. `screened.jsonl` / `unseen52`).
3. **Strict 12.0h Private-Split Wall-Clock Gate ($w(0.15)$)**: Because unresolved tasks run longer than solved ones and private accuracy sits near $\approx 15\%$, every arm is gated on the success-reweighted wall projection:
   $$w(0.15) = 0.15 \cdot \overline{t}_{\text{resolved}} + 0.85 \cdot \overline{t}_{\text{unresolved}}, \qquad T_{120} = \frac{120 \cdot w(0.15) + 900\text{ s}}{3600} \le 11.0\text{ h}$$
4. **CPU Pre-Flight Before GPU Spend**: Runs recursive `compile_submission`, `AgentTool` (`skip_summarization: false`), ADK session-state placeholder regex validation, and multi-bundle adapter checks before starting vLLM.
"""
        )
    )

    # Cell 1: Environment & Wheelhouse Setup
    cells.append(
        nbf.v4.new_code_cell(
            """import glob
import importlib
import logging
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import zipfile
from pathlib import Path
import pandas as pd

os.environ["TRANSFORMERS_NO_TF"] = "1"
os.environ["TRANSFORMERS_NO_FLAX"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["VLLM_NO_USAGE_STATS"] = "1"
os.environ["VLLM_WORKER_MULTIPROC_METHOD"] = "spawn"
os.environ["VLLM_ENGINE_READY_TIMEOUT_S"] = "1200"
os.environ["VLLM_MEMORY_PROFILER_ESTIMATE_CUDAGRAPHS"] = "1"
os.environ["NCCL_DEBUG"] = "WARN"
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
os.environ["LITELLM_TELEMETRY"] = "False"
os.environ["LITELLM_LOG"] = "WARNING"
os.environ["OPENAI_API_KEY"] = os.environ.get("OPENAI_API_KEY", "EMPTY")
os.environ["LOCAL_API_KEY"] = os.environ.get("LOCAL_API_KEY", "EMPTY")
os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
os.environ["OTEL_SDK_DISABLED"] = "true"
os.environ["OTEL_PYTHON_DISABLED"] = "true"


def configure_logging() -> None:
    for name in (
        "LiteLLM",
        "LiteLLM Router",
        "LiteLLM Proxy",
        "litellm",
        "httpx",
        "httpcore",
        "openai",
        "urllib3",
        "opentelemetry",
    ):
        lg = logging.getLogger(name)
        lg.setLevel(logging.WARNING)
        if "litellm" in name.lower():
            lg.propagate = False
            lg.handlers.clear()


configure_logging()

WHEELHOUSE_DIR = Path("/kaggle/input/datasets/metric/gemma-4-developer-agent-wheelhouse")
if not WHEELHOUSE_DIR.exists():
    cand_wh = list(Path("/kaggle/input").glob("**/gemma-4-developer-agent-wheelhouse"))
    if cand_wh:
        WHEELHOUSE_DIR = cand_wh[0]

WORKING_DIR = Path("/kaggle/working") if Path("/kaggle/working").exists() else Path("./working")
WORKING_DIR.mkdir(parents=True, exist_ok=True)

if WHEELHOUSE_DIR.exists():
    print(f"Detected competition wheelhouse at {WHEELHOUSE_DIR}")
    for pth_pattern in (
        "/usr/local/lib/python*/dist-packages/*cutlass*.pth",
        "/usr/local/lib/python*/site-packages/*cutlass*.pth",
    ):
        for pth in glob.glob(pth_pattern):
            try:
                os.unlink(pth)
            except OSError:
                pass

    tmp_whl = Path("/tmp/wheelhouse")
    tmp_whl.mkdir(parents=True, exist_ok=True)
    for w in WHEELHOUSE_DIR.glob("*.whl"):
        if "cutlass" in w.name.lower():
            continue
        target_name = w.name.replace("cu128", "+cu128") if ("cu128" in w.name and "+" not in w.name) else w.name
        target = tmp_whl / target_name
        if not target.exists():
            try:
                os.symlink(w, target)
            except OSError:
                shutil.copyfile(w, target)

    wheels = sorted(str(w) for w in tmp_whl.glob("*.whl"))
    print(f"Installing {len(wheels)} wheels from {tmp_whl}...")
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall", *wheels], check=True)
    importlib.invalidate_caches()
    configure_logging()
    print("Wheelhouse installation complete.")
else:
    print("Running outside Kaggle wheelhouse environment (using local packages if installed).")
"""
        )
    )

    # Cell 2: Benchmark Task Curation (Discriminating Public OR External OOD)
    cells.append(
        nbf.v4.new_code_cell(
            """import json

# Choose preset:
#   'sound20'    -> Fast 20-task verified E_fix4 discriminating public slice
#   'campaign40' -> Full 40-task repo-stratified discriminating public benchmark (recommended for significance)
#   'all_sound'  -> All 105 verified discriminating public tasks
#   'external'   -> Attached external OOD tasks JSONL (e.g. screened.jsonl / unseen52.jsonl)
TASK_PRESET = "sound20"
EXTERNAL_DATA_DIR = None  # e.g. Path("/kaggle/input/my-ood-tasks")

DATA_DIR = Path("/kaggle/input/competitions/gemma-4-developer-agent")
if not DATA_DIR.exists():
    cand_comp = [p for p in Path("/kaggle/input").glob("**/tasks.jsonl")] if Path("/kaggle/input").exists() else []
    DATA_DIR = cand_comp[0].parent if cand_comp else Path(".")

if TASK_PRESET == "external" and EXTERNAL_DATA_DIR is not None:
    TASK_ROOT = Path(EXTERNAL_DATA_DIR)
else:
    TASK_ROOT = DATA_DIR

TASKS_PATH = TASK_ROOT / "tasks.jsonl"
if TASK_PRESET == "external" and not TASKS_PATH.exists():
    for alt in ("screened.jsonl", "unseen52.jsonl", "ood_tasks.jsonl"):
        if (TASK_ROOT / alt).exists():
            TASKS_PATH = TASK_ROOT / alt
            break

assert TASKS_PATH.exists(), f"Tasks file not found at {TASKS_PATH}"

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

SOUND_20_TASKS = [
    "fastapi_14492", "fastapi_14301", "fastapi_15280", "fastapi_15588",
    "fastapi_15589", "fastapi_15661", "fastapi_5077",  "fastapi_12942",
    "fastapi_14262", "fastapi_9753",
    "requests_6644", "requests_7315",
    "rich_3052", "rich_3105", "rich_3278", "rich_3454",
    "rich_3777", "rich_3905", "rich_3935", "rich_4075",
]

NON_DISCRIMINATING_PUBLIC_TASKS = {
    "fastapi_14077", "fastapi_14186", "fastapi_14851", "fastapi_15745",
    "fastapi_15763", "fastapi_15785", "httpx_3672",    "requests_6589",
    "requests_6592", "requests_6629", "requests_6757", "requests_7328",
    "requests_7433", "requests_7502", "requests_7505", "rich_3064",
    "rich_3130",     "rich_3296",     "rich_3469",     "rich_3472",
    "rich_3486",     "rich_3782",     "rich_4070",     "rich_4079",
}

with open(TASKS_PATH, "r", encoding="utf-8") as f:
    raw_tasks = [json.loads(line) for line in f if line.strip()]

by_id = {t["instance_id"]: t for t in raw_tasks}
if TASK_PRESET == "sound20":
    benchmark_tasks = [by_id[tid] for tid in SOUND_20_TASKS if tid in by_id]
elif TASK_PRESET == "campaign40":
    benchmark_tasks = [by_id[tid] for tid in CAMPAIGN_40_TASKS if tid in by_id]
elif TASK_PRESET == "all_sound":
    benchmark_tasks = [t for t in raw_tasks if t["instance_id"] not in NON_DISCRIMINATING_PUBLIC_TASKS]
elif TASK_PRESET == "external":
    benchmark_tasks = raw_tasks
else:
    raise ValueError(f"Unsupported TASK_PRESET: {TASK_PRESET}")

SELECTED_IDS = [t["instance_id"] for t in benchmark_tasks]
task_dict = {t["instance_id"]: t for t in benchmark_tasks}
print(f"Loaded {len(benchmark_tasks)} tasks using preset={TASK_PRESET!r} from {TASKS_PATH}")

task_rows = []
for t in benchmark_tasks:
    patch = t.get("patch", "")
    files = [l for l in patch.splitlines() if l.startswith("--- a/")]
    added = [l for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++")]
    task_rows.append({
        "instance_id": t["instance_id"],
        "repo": t["repo"],
        "files_changed": len(files),
        "added_lines": len(added),
        "problem_len": len(t["problem_statement"]),
    })

bench_df = pd.DataFrame(task_rows)
print(
    f"Multi-file tasks: {(bench_df['files_changed'] > 1).sum()}/{len(bench_df)} | "
    f"Long issues (>=1000 chars): {(bench_df['problem_len'] >= 1000).sum()}/{len(bench_df)}"
)
bench_df.head(20)
"""
        )
    )

    # Cell 3: Agent Setup & Recursive CPU Preflight Compilation Validation
    cells.append(
        nbf.v4.new_code_cell(
            """import yaml

# Resolve Baseline (Agent A = agent_v35) and Candidate (Agent B = agent_v37)
def _locate_bundle(name: str, working_sub: str) -> Path:
    dst = WORKING_DIR / working_sub
    if dst.exists():
        shutil.rmtree(dst)
    candidates = [
        Path(name),
        Path(f"/kaggle/input/{name}"),
        *([p.parent for p in Path("/kaggle/input").glob(f"**/{name}/agent.yaml")] if Path("/kaggle/input").exists() else []),
    ]
    for cand in candidates:
        if cand.is_dir() and (cand / "agent.yaml").is_file():
            shutil.copytree(cand, dst, ignore=shutil.ignore_patterns(".*", "__pycache__", "*.pyc"))
            print(f"Loaded {name} from {cand} -> {dst}")
            return dst
    zip_cand = Path(f"submission_{name.replace('agent_', '')}.zip")
    if zip_cand.is_file():
        dst.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_cand, "r") as zf:
            zf.extractall(dst)
        print(f"Unpacked {zip_cand} -> {dst}")
        return dst
    raise FileNotFoundError(f"Could not locate bundle directory or archive for {name!r}")


AGENT_A_DIR = _locate_bundle("agent_v35", "agent_baseline_v35")
AGENT_B_DIR = _locate_bundle("agent_v37", "agent_candidate_v37")


def load_bundle_eval_config(adir: Path) -> dict:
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


EVAL_CFG_A = load_bundle_eval_config(AGENT_A_DIR)
EVAL_CFG_B = load_bundle_eval_config(AGENT_B_DIR)
print("Eval Config A:", EVAL_CFG_A)
print("Eval Config B:", EVAL_CFG_B)

# Exact ADK session-state template regex check (google-adk 1.36.1)
_ADK_TMPL_RE = re.compile(r"\\{+[^{}]*\\}+")
ALLOWED_SESSION_KEYS_ALWAYS = {"problem_description"}
ALLOWED_SESSION_KEYS_OPT = {"hints"}
GRAPH_TOOLS = {"search_similar_code", "get_code_neighbors", "get_code_subgraph"}


def preflight_validate_bundle(adir: Path, label: str) -> set[str]:
    from adk_submission import (
        ModelRegistry,
        ToolRegistry,
        compile_submission,
        discover_adapters,
        discover_declared_models,
        discover_skills,
        validate_directory,
    )
    from google.adk.models.lite_llm import LiteLlm
    from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS, build_submission_limits

    limits, gen_constraints = build_submission_limits()
    sub_dir = validate_directory(adir, limits=limits)
    declared_models = discover_declared_models(adir)
    assert len(declared_models) == 1, f"{label}: Expected 1 declared model, got {declared_models}"

    adapters = discover_adapters(adir, adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    skills = discover_skills(adir, limits=limits)
    assert not getattr(skills, "skills", None), f"{label}: Unexpected skills in bundle"

    tools_reg = ToolRegistry()
    for tn in (
        "run_command", "read_file", "edit_file", "write_file",
        "get_status", "submit_patch",
        "search_similar_code", "get_code_neighbors", "get_code_subgraph",
    ):
        tools_reg.register(tn, lambda *a, _tn=tn, **kw: {"tool": _tn})

    models_reg = ModelRegistry()
    for m in declared_models:
        norm = m.split("/", 1)[-1] if "/" in m else m
        models_reg.register(m, LiteLlm(model=f"openai/{norm}"))

    root_agent = compile_submission(
        submission_dir=adir,
        tool_registry=tools_reg,
        model_registry=models_reg,
        limits=limits,
        generation_constraints=gen_constraints,
        adapter_manifest=adapters,
    )

    seen = set()

    def _audit(ag, role="root", skip_sum=None):
        if id(ag) in seen:
            return
        seen.add(id(ag))
        instr = str(getattr(ag, "instruction", "") or "")
        tools = []
        agent_tools = []
        for t in getattr(ag, "tools", None) or []:
            if getattr(t, "agent", None) is not None:
                agent_tools.append((t.agent, getattr(t, "skip_summarization", False)))
            else:
                tools.append(getattr(t, "name", None) or getattr(t, "__name__", ""))

        bad_graph = [t for t in tools if t in GRAPH_TOOLS]
        assert not bad_graph, f"{label}/{ag.name}: Graph tools forbidden: {bad_graph}"
        if role.startswith("agent_tool:"):
            assert skip_sum is False, f"{label}/{ag.name}: skip_summarization must be False"

        for m in _ADK_TMPL_RE.finditer(instr):
            raw = m.group(0)
            inner = raw.lstrip("{").rstrip("}").strip()
            opt = inner.endswith("?")
            key = inner[:-1] if opt else inner
            if key in ALLOWED_SESSION_KEYS_ALWAYS:
                continue
            if key in ALLOWED_SESSION_KEYS_OPT:
                assert opt, f"{label}/{ag.name}: {raw} must be optional with '?'"
                continue
            if key.isidentifier():
                raise AssertionError(f"{label}/{ag.name}: Unbound ADK state placeholder {raw!r} would crash at runtime!")

        gc = getattr(ag, "generate_content_config", None)
        tc = getattr(gc, "thinking_config", None) if gc else None
        mot = getattr(gc, "max_output_tokens", None) if gc else None
        tb = getattr(tc, "thinking_budget", None) if tc else None
        if mot is not None and tb is not None:
            assert (mot - tb) >= 2048, f"{label}/{ag.name}: headroom {mot - tb} too small"

        print(f"  [{label}] {role:<22} name={ag.name:<10} bytes={len(instr.encode()):<5} tools={tools} mot={mot} tb={tb}")
        for child, c_skip in agent_tools:
            _audit(child, f"agent_tool:{child.name}", c_skip)
        for sub in getattr(ag, "sub_agents", None) or []:
            _audit(sub, f"sub_agent:{sub.name}", None)

    print(f"Compiling & verifying {label} ({len(sub_dir.all_files)} files):")
    _audit(root_agent)
    return declared_models


try:
    MODELS_A = preflight_validate_bundle(AGENT_A_DIR, "Baseline_A")
    MODELS_B = preflight_validate_bundle(AGENT_B_DIR, "Candidate_B")
    print("Recursive adk_submission preflight PASSED for both bundles.")
except ImportError as e:
    print(f"Skipping native adk_submission preflight (package unavailable locally: {e}). Use scripts/validate_submission.py on CPU.")
    MODELS_A = {"gemma-4-31b-it-qat-w4a16-ct"}
    MODELS_B = {"gemma-4-31b-it-qat-w4a16-ct"}
"""
        )
    )

    # Cell 4: Start Shared vLLM Server (Multi-Bundle Adapter & Model Discovery)
    cells.append(
        nbf.v4.new_code_cell(
            """MODEL_NAME = next(iter(MODELS_B))
for prefix in ("openai/", "google/", "hosted_vllm/", "custom/"):
    if MODEL_NAME.startswith(prefix):
        MODEL_NAME = MODEL_NAME[len(prefix):]

server_instance = None
models = None
ad_a = None
ad_b = None

try:
    import litellm
    import torch
    from adk_submission import AdapterManifest, VllmConfig, VllmServer, discover_adapters
    from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS

    litellm.drop_params = True

    MODEL_PATH = Path(f"/kaggle/input/models/google/gemma-4/other/{MODEL_NAME}/2")
    if not MODEL_PATH.exists() and Path("/kaggle/input/models").exists():
        alt_paths = sorted(Path("/kaggle/input/models").glob(f"**/{MODEL_NAME}/**"))
        alt_paths = [p for p in alt_paths if (p / "config.json").is_file()]
        if alt_paths:
            MODEL_PATH = alt_paths[0]
    assert MODEL_PATH.exists(), f"Model weights not found for {MODEL_NAME}"

    gpu_count = torch.cuda.device_count() if torch.cuda.is_available() else 0
    assert gpu_count >= 1, "No CUDA GPU attached to session."
    tp_size = 4 if gpu_count >= 4 else (2 if gpu_count >= 2 else 1)

    ad_a = discover_adapters(str(AGENT_A_DIR), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    ad_b = discover_adapters(str(AGENT_B_DIR), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    merged_adapters = {}
    merged_adapters.update(getattr(ad_a, "adapters", {}) or {})
    merged_adapters.update(getattr(ad_b, "adapters", {}) or {})
    combined_manifest = AdapterManifest(adapters=merged_adapters)
    max_rank = max((getattr(i, "rank", None) or 0 for i in merged_adapters.values()), default=0)

    extra_args = (
        ("--hf-overrides", '{"architectures": ["Gemma4ForCausalLM"], "model_type": "gemma4"}')
        if "12b" in MODEL_NAME.lower()
        else ()
    )

    vllm_cfg = VllmConfig(
        model=str(MODEL_PATH),
        port=8000,
        host="127.0.0.1",
        tool_call_parser="gemma4",
        reasoning_parser="gemma4",
        max_model_len=32768,
        dtype="bfloat16" if torch.cuda.is_bf16_supported() else "auto",
        gpu_memory_utilization=0.90,
        enable_auto_tool_choice=True,
        enable_lora=bool(merged_adapters),
        max_loras=max(1, len(merged_adapters)),
        max_lora_rank=max(128, max_rank) if merged_adapters else 128,
        scheduler_reserve_full_isl=False,
        tensor_parallel_size=tp_size,
        startup_timeout=60 * 25,
        extra_args=list(extra_args),
    )

    print(f"Starting vLLM for {MODEL_NAME} (GPUs={gpu_count}, TP={tp_size}, adapters={sorted(merged_adapters)})...")
    server_instance = VllmServer(vllm_cfg, adapter_manifest=combined_manifest if merged_adapters else None)
    server_instance.start()
    print(f"vLLM server ready at {server_instance.base_url}")

    all_aliases = sorted(set(MODELS_A) | set(MODELS_B) | {MODEL_NAME})
    models = server_instance.create_model_registry(
        aliases=all_aliases,
        model_prefix="openai/",
        api_key=os.environ.get("LOCAL_API_KEY", "EMPTY"),
    )
except Exception as e:
    print(f"vLLM startup skipped or failed: {e}")
    print("Attach a GPU accelerator + Gemma 4 model input in Kaggle to run live inference.")
"""
        )
    )

    # Cell 5: Paired Head-to-Head Evaluation Engine (Per-Bundle eval_config.yaml)
    cells.append(
        nbf.v4.new_code_cell(
            """import asyncio
import concurrent.futures


def run_sync(coro_or_fn, *args, **kwargs):
    if callable(coro_or_fn) and not asyncio.iscoroutine(coro_or_fn):
        fn = lambda: coro_or_fn(*args, **kwargs)
    else:
        fn = lambda: coro_or_fn
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None and loop.is_running():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(fn())).result()
    return asyncio.run(fn())


results_log = []
RESULTS_CSV = WORKING_DIR / "benchmark_results.csv"

if models is None:
    print("Live GPU evaluation skipped (models is None — no active vLLM server).")
else:
    from google.adk.agents.context_cache_config import ContextCacheConfig
    from google.adk.apps._configs import EventsCompactionConfig
    from swegemma.config import EvalConfig, build_submission_limits
    from swegemma.evaluate import Evaluator
    from swegemma.models import load_tasks

    limits, gen_constraints = build_submission_limits()

    def build_evaluator_for(agent_dir: Path, eval_cfg: dict, adapter_manifest, name: str) -> Evaluator:
        snap_dir = TASK_ROOT / "snapshots"
        if not snap_dir.exists():
            snap_dir = DATA_DIR / "snapshots"
        wheels_dir = TASK_ROOT / "wheels"
        if not wheels_dir.exists():
            wheels_dir = DATA_DIR / "wheels"

        return Evaluator(
            EvalConfig(
                tasks_path=TASKS_PATH,
                snapshots_dir=snap_dir,
                results_dir=WORKING_DIR / f"results_{name}",
                submission_dir=agent_dir,
                models=models,
                sandbox="subprocess",
                timeout_seconds=eval_cfg["timeout_seconds"],
                verification_timeout_seconds=300,
                max_time_minutes=eval_cfg["max_time_minutes"],
                max_tool_calls=eval_cfg["max_tool_calls"],
                max_turns=eval_cfg["max_turns"],
                limits=limits,
                generation_constraints=gen_constraints,
                adapter_manifest=adapter_manifest,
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

    evaluator_a = build_evaluator_for(AGENT_A_DIR, EVAL_CFG_A, ad_a, "baseline_v35")
    evaluator_b = build_evaluator_for(AGENT_B_DIR, EVAL_CFG_B, ad_b, "candidate_v37")

    all_task_objs = {t.instance_id: t for t in load_tasks(TASKS_PATH)}
    bench_task_objs = [all_task_objs[tid] for tid in SELECTED_IDS if tid in all_task_objs]

    print(f"Starting paired evaluation on {len(bench_task_objs)} tasks...")
    print("=" * 88)

    for idx, task in enumerate(bench_task_objs, start=1):
        print(f"[{idx:02d}/{len(bench_task_objs)}] Task: {task.instance_id} ({task.repo})")
        res_a = run_sync(evaluator_a.evaluate_task, task=task, task_index=idx, total_tasks=len(bench_task_objs))
        res_b = run_sync(evaluator_b.evaluate_task, task=task, task_index=idx, total_tasks=len(bench_task_objs))

        patch_a = (res_a.agent_patch or "").strip()
        patch_b = (res_b.agent_patch or "").strip()

        row = {
            "instance_id": task.instance_id,
            "repo": task.repo,
            "resolved_a": bool(res_a.resolved),
            "resolved_b": bool(res_b.resolved),
            "exit_a": res_a.test_exit_code,
            "exit_b": res_b.test_exit_code,
            "tools_a": int(res_a.tool_calls or 0),
            "tools_b": int(res_b.tool_calls or 0),
            "llm_calls_a": int(res_a.total_llm_calls or 0),
            "llm_calls_b": int(res_b.total_llm_calls or 0),
            "time_a": round(float(res_a.duration_seconds), 1),
            "time_b": round(float(res_b.duration_seconds), 1),
            "patch_len_a": len(patch_a),
            "patch_len_b": len(patch_b),
            "error_a": res_a.error or "",
            "error_b": res_b.error or "",
            "patch_a": patch_a,
            "patch_b": patch_b,
        }
        results_log.append(row)
        pd.DataFrame(results_log).to_csv(RESULTS_CSV, index=False)

        sa = "PASS" if row["resolved_a"] else "FAIL"
        sb = "PASS" if row["resolved_b"] else "FAIL"
        print(f"   A (v35): {sa:<4} calls={row['tools_a']:>2} turns={row['llm_calls_a']:>2} time={row['time_a']:>5.1f}s patch={row['patch_len_a']}B")
        print(f"   B (v37): {sb:<4} calls={row['tools_b']:>2} turns={row['llm_calls_b']:>2} time={row['time_b']:>5.1f}s patch={row['patch_len_b']}B")

    print("=" * 88)
    print(f"Paired benchmark complete. Saved {len(results_log)} rows to {RESULTS_CSV}")
"""
        )
    )

    # Cell 6: Paired Scorecard, McNemar Significance, w(0.15) Runtime Gate & Failure Taxonomy
    cells.append(
        nbf.v4.new_code_cell(
            """eval_df = pd.DataFrame(results_log)
GATE_PASS_W015 = False

if eval_df.empty:
    print("No live benchmark results collected yet (CPU/dry-run mode).")
else:
    n = len(eval_df)
    solved_a = int(eval_df["resolved_a"].sum())
    solved_b = int(eval_df["resolved_b"].sum())

    wins_b = int(((eval_df["resolved_b"] == True) & (eval_df["resolved_a"] == False)).sum())
    wins_a = int(((eval_df["resolved_a"] == True) & (eval_df["resolved_b"] == False)).sum())
    ties_pass = int(((eval_df["resolved_a"] == True) & (eval_df["resolved_b"] == True)).sum())
    ties_fail = int(((eval_df["resolved_a"] == False) & (eval_df["resolved_b"] == False)).sum())

    n_disc = wins_b + wins_a
    if n_disc > 0:
        k = min(wins_b, wins_a)
        p_val = min(1.0, 2.0 * sum(math.comb(n_disc, i) * (0.5 ** n_disc) for i in range(k + 1)))
    else:
        p_val = 1.0


    def arm_metrics(sfx: str, max_calls: int) -> dict:
        walls = sorted(float(x) for x in eval_df[f"time_{sfx}"])
        res_w = [float(x) for x, ok in zip(eval_df[f"time_{sfx}"], eval_df[f"resolved_{sfx}"]) if ok]
        unr_w = [float(x) for x, ok in zip(eval_df[f"time_{sfx}"], eval_df[f"resolved_{sfx}"]) if not ok]
        mean_w = statistics.mean(walls)
        p95_w = walls[int(0.95 * (n - 1))]
        mean_res = statistics.mean(res_w) if res_w else mean_w
        mean_unr = statistics.mean(unr_w) if unr_w else mean_w
        w015 = 0.15 * mean_res + 0.85 * mean_unr
        h_unw = (120.0 * mean_w + 900.0) / 3600.0
        h_w015 = (120.0 * w015 + 900.0) / 3600.0
        empty_f1 = int((eval_df[f"patch_len_{sfx}"] == 0).sum())
        call_cap = int((eval_df[f"tools_{sfx}"] >= max_calls).sum())
        timeouts = int(eval_df[f"error_{sfx}"].fillna("").str.lower().str.contains("timeout").sum())
        wrong_fix = int(((eval_df[f"resolved_{sfx}"] == False) & (eval_df[f"patch_len_{sfx}"] > 0)).sum())
        return {
            "mean_s": mean_w,
            "p95_s": p95_w,
            "res_mean_s": mean_res,
            "unr_mean_s": mean_unr,
            "w015_s": w015,
            "h_unweighted": h_unw,
            "h_w015": h_w015,
            "empty_f1": empty_f1,
            "call_cap": call_cap,
            "timeouts": timeouts,
            "wrong_fix": wrong_fix,
        }

    m_a = arm_metrics("a", EVAL_CFG_A["max_tool_calls"])
    m_b = arm_metrics("b", EVAL_CFG_B["max_tool_calls"])
    GATE_PASS_W015 = m_b["h_w015"] <= 11.5

    print("=" * 84)
    print("               SWE-GEMMA PAIRED SCORECARD & 12h OOD RUNTIME GATE               ")
    print("=" * 84)
    print(f"Tasks Evaluated : {n} ({TASK_PRESET})")
    print(f"Agent A (v35)   : {solved_a}/{n} ({solved_a/n*100:.1f}%) | mean={m_a['mean_s']:.1f}s | w(0.15)={m_a['w015_s']:.1f}s -> N120={m_a['h_w015']:.2f}h")
    print(f"Agent B (v37)   : {solved_b}/{n} ({solved_b/n*100:.1f}%) | mean={m_b['mean_s']:.1f}s | w(0.15)={m_b['w015_s']:.1f}s -> N120={m_b['h_w015']:.2f}h")
    print(f"Quality Delta   : {solved_b - solved_a:+d} tasks | Discordant: B-only={wins_b}, A-only={wins_a} | McNemar p={p_val:.4f}")
    print("-" * 84)
    print(f"Failure Audit A : F1_empty={m_a['empty_f1']}, wrong_patch={m_a['wrong_fix']}, call_capped={m_a['call_cap']}, timeouts={m_a['timeouts']}")
    print(f"Failure Audit B : F1_empty={m_b['empty_f1']}, wrong_patch={m_b['wrong_fix']}, call_capped={m_b['call_cap']}, timeouts={m_b['timeouts']}")
    gate_label = "PASS (<= 11.0h reserve)" if m_b["h_w015"] <= 11.0 else ("BORDERLINE (11.0-11.5h)" if m_b["h_w015"] <= 11.5 else "FAIL (>= 11.5h cutoff risk!)")
    print(f"N=120 w(0.15)   : {m_b['h_w015']:.2f}h -> {gate_label}")
    print("=" * 84)

    disc_df = eval_df[eval_df["resolved_a"] != eval_df["resolved_b"]]
    if not disc_df.empty:
        print(f"\\nDiscordant Tasks ({len(disc_df)}):")
        for _, r in disc_df.iterrows():
            print(f"  - {r['instance_id']} ({r['repo']}): A={r['resolved_a']} ({r['time_a']}s) vs B={r['resolved_b']} ({r['time_b']}s)")
"""
        )
    )

    # Cell 7: Gate-Enforced Clean Packaging & Zip Verification
    cells.append(
        nbf.v4.new_code_cell(
            """try:
    from swegemma.config import ALLOWED_SUBMISSION_EXTENSIONS, MAX_SUBMISSION_SIZE_BYTES
except ImportError:
    ALLOWED_SUBMISSION_EXTENSIONS = frozenset({".yaml", ".yml", ".md", ".txt", ".py", ".json", ".safetensors"})
    MAX_SUBMISSION_SIZE_BYTES = 3 * 1024 * 1024 * 1024

if eval_df.empty:
    print("No live GPU results present: defaulting dry-run packaging preview to Candidate B (agent_v37).")
    WINNER_DIR = AGENT_B_DIR
    winner_name = "Candidate (agent_v37)"
elif not GATE_PASS_W015 and eval_df["resolved_a"].sum() > 0:
    print("WARNING: Candidate B failed the 120-task w(0.15) < 11.5h runtime gate! Falling back to Baseline A.")
    WINNER_DIR = AGENT_A_DIR
    winner_name = "Baseline (agent_v35)"
elif int(eval_df["resolved_b"].sum()) >= int(eval_df["resolved_a"].sum()):
    WINNER_DIR = AGENT_B_DIR
    winner_name = "Candidate (agent_v37)"
else:
    WINNER_DIR = AGENT_A_DIR
    winner_name = "Baseline (agent_v35)"

print(f"Packaging {winner_name} from {WINNER_DIR}...")
try:
    preflight_validate_bundle(WINNER_DIR, "FinalWinner")
except ImportError:
    print("Skipping native final preflight (CPU mode); verify with scripts/validate_submission.py --zip.")

zip_path = WORKING_DIR / ("submission_preview_v37.zip" if eval_df.empty else "submission.zip")
with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
    for root, _, files in os.walk(WINNER_DIR):
        for fn in sorted(files):
            if fn.startswith("."):
                continue
            fp = Path(root) / fn
            assert not fp.is_symlink(), f"Forbidden symlink: {fp}"
            zf.write(fp, fp.relative_to(WINNER_DIR))

with zipfile.ZipFile(zip_path, "r") as zf:
    assert zf.testzip() is None, "Corrupt zip CRC"
    infos = zf.infolist()
    total_unpacked = sum(i.file_size for i in infos)
    assert total_unpacked < MAX_SUBMISSION_SIZE_BYTES, f"Archive exceeds 3 GiB limit: {total_unpacked}"
    for i in infos:
        if not i.is_dir():
            assert Path(i.filename).suffix.lower() in ALLOWED_SUBMISSION_EXTENSIONS, f"Disallowed extension: {i.filename}"

print(f"Packaged {zip_path} ({zip_path.stat().st_size / 1024:.1f} KB, {len(infos)} entries).")
print("Submit ONLY after verifying paired gain >= baseline AND N=120 w(0.15) <= 11.0h.")
"""
        )
    )

    nb.cells = cells
    for i, cell in enumerate(nb.cells):
        if cell.cell_type == "code":
            ast.parse(cell.source)

    output_path = Path("local_eval_benchmark.ipynb")
    with open(output_path, "w", encoding="utf-8") as f:
        nbf.write(nb, f)

    nbf.validate(nb)
    print(f"Successfully generated & validated {output_path} ({len(cells)} cells).")


if __name__ == "__main__":
    main()
