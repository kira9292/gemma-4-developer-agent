# Gemma 4 Developer Agent — Kaggle Competition (`zoro9292`)

**Google – The Gemma 4 Developer Agent Competition** · SWE-bench style autonomous Python bug-fixing agent under Google ADK (`1.36.1`), `swegemma` (`0.2.11`), and vLLM (`0.19.1`) on `4× NVIDIA L4`.

> Autonomous software engineering agent that resolves real-world GitHub Python issues via minimal `git diff` patches under a strict `28` tool-call, `8`-minute/task, and `12`-hour global evaluation envelope across `~120` hidden tasks.

---

## Final Competition Results (Closed Dec 2, 2026)

| Track / Metric | Rank | Score | Notes |
|---|---:|---:|---|
| **Official Private Leaderboard** | **494 / 7,238** | **0.17** | **Top 6.83% — Bronze Medal** *(top 10% cutoff ≈ 723)* |
| **Official Public Leaderboard** | **1,113 / 7,238** | **0.18** | Top 15.38% |
| **Best Unselected Private Submission (`agent_v28`)** | — *(tied #2–#4 score)* | **0.22** | `public=0.17`, `private=0.22` (`57948292`, Nov 3) |

### Key Submissions Across 43 Iterations (`zoro9292`)

| Ref | Version | Public LB | **Private LB** | Architecture & Config Highlights |
|---|---|---:|---:|---|
| `57948292` | **`agent_v28`** | 0.17 | **0.22** | Single `LlmAgent`, 6 core tools, `5.46 KB` prompt, `T=0.2`, `tb=4096`, `timeout=300s`, Call-12 edit deadline |
| `57499896` | **`agent_v14` (Re)** | **0.18** | **0.17** | Single `LlmAgent`, 6 tools, `5.46 KB` prompt, `T=0.2`, `tb=4096`, `timeout=240s` |
| `57754106` | **`agent_v24`** | 0.17 | **0.17** | Single `LlmAgent`, 6 tools, `3.24 KB` prompt, `T=1.0`, `top_p=0.95`, `top_k=64`, `tb=4096` |
| `58092014` | **`agent_v31`** | 0.15 | **0.17** | 5 tools (no `write_file`), `34` calls, `timeout=60s`, `T=0.2` |
| `57372878` | **`agent_v17`** | 0.15 | **0.17** | `v14` + `{problem_description?}` ADK state anchor |
| `57807565` | **`agent_v26`** | **0.18** | 0.15 | `v24`-family + `timeout=300s` + heredoc fallback |
| `59026759` | **`agent_v40`** | **0.18** | 0.13 | `SequentialAgent` (`solver` + fresh-context `verifier` via `output_key`) |
| `59255552` | **`agent_v43`** | **0.18** | 0.13 | `SequentialAgent`, soft 8-call floor + `py_compile` verifier |

> **Why `v28` generalized best:** On ~58–60 public tasks (`~0.017` per task), public scores had high binomial variance (`0.24` public teams averaged `0.151` private). The lean single-agent architecture (`agent_v28`) avoided multi-stage handoff context loss and hit `0.22` on the private split—tied with ranks #2–#4 globally (`zegggg`, `Frank G.`, `SkyeWalk`), behind #1 `Yurnero` (`0.34`).

---

## Best Agent Architecture (`agent_v28`)

```text
agent_v28/
├── agent.yaml          # Single LlmAgent — gemma-4-31b-it-qat-w4a16-ct (6 core tools)
├── eval_config.yaml    # timeout_seconds=300, max_tool_calls=28, max_time_minutes=8, max_turns=80
├── configs/
│   └── sampling.yaml   # temperature=0.2, top_p=0.95, max_output_tokens=8192, tb=4096, include_thoughts=true
└── prompts/
    └── system.md       # 5,463 B: Extract -> Locate (Calls 1-6) -> Edit (by Call 12) -> Compile/Verify -> Submit
```

Also included for research comparison:
- **`agent_v37/`** — Multi-agent `AgentTool` hub (`swe_hub` + read-only `locator` + `reviewer`) with strict ADK schema validation.
- **`agent_v39/` – `agent_v43/`** — Two-stage `SequentialAgent` (`solver` + fresh-context `verifier` via `output_key: solver_handoff`).

---

## Seven Empirical Findings (from 43 Iterations)

1. **Zero-Brace ADK Invariant:** Unescaped `{var}` in system prompts triggers `google-adk` `inject_session_state` `KeyError` at runtime unless matching an active `session.state` key (`{problem_description}`, optional `{hints?}`).
2. **Prompt Bloat & Call-12 Horizon:** Expanding the prompt past `6 KB` adds pre-edit overthinking (`v15`: `9.0 KB` → `0.10` public); enforcing an edit by **Call 12** prevents losing runs to context compaction.
3. **`14,336`-Token Compaction & Output Headroom:** Keeping `max_output_tokens: 8192` preserves `24,576` input tokens inside vLLM's `32,768` window, and bounded `read_file` ranges delay lossy compaction (`EventsCompactionConfig`).
4. **vLLM `gemma4_tool_parser` Hazards:** Numbered prefixes in thoughts (`[call N/28]`) leak `1.command` keys (`v30`), and backticks/multiline strings break `<|"|>` parsing — mitigated by forbidding array args and adding a 2-strike Python replacement fallback.
5. **Harness & Grader Couplings:** Use `python3 -m pytest` (avoids installed `site-packages` shadowing `/workspace`), preserve exit codes without bare `| tail`, and keep scratch scripts in `/tmp` because `submit_patch()` runs `git add -N .`.
6. **Omit AST Code-Graph Tools:** Declaring `get_code_neighbors`, `search_similar_code`, or `get_code_subgraph` injects extra prompt guidance toward graphs with 0% `async def` indexing coverage.
7. **Keep Thinking Enabled & Guard the 12h Wall:** Disabling `include_thoughts` slows convergence and drops accuracy; `thinking_budget` `2048`–`4096` with `28` calls and `<= 8 min/task` finishes reliably under the 12h global limit.

See [`paper_track_writeup.md`](paper_track_writeup.md) and [`paper_track_notebook.ipynb`](paper_track_notebook.ipynb) for the full ablation write-up.

---

## Repository Structure

```text
├── agent_v1/ ... agent_v43/   # Chronological agent iterations (YAML configs + prompts)
├── sample_submission/         # Official competition starter template
├── docker/                    # Competition Dockerfile definitions & sandbox shims
├── scripts/
│   ├── validate_submission.py # Strict ADK + swegemma compiler & safety validator
│   ├── package_submission.py  # Clean zip packaging with root-config & extension checks
│   ├── run_local_benchmark.py # Paired agent evaluation harness + E_fix4 task presets + w(0.15) 12h gate
│   ├── build_notebook.py      # Generates local_eval_benchmark.ipynb
│   ├── build_paper_notebook.py# Generates paper_track_notebook.ipynb
│   ├── test_local_pipeline.py # Fast local smoke suite (structure, keywords, edit simulation)
│   └── inspect_tasks.py       # Inspect public tasks.jsonl metadata
├── tasks.jsonl                # 129 public practice tasks (fastapi, rich, requests, httpx)
├── eval_data/tasks_subset.jsonl
├── local_eval_benchmark.ipynb # GPU paired benchmark & w(0.15) 12h gate notebook
├── paper_track_writeup.md     # Mechanistic ablation paper
└── paper_track_notebook.ipynb # Reproducible CPU ablation notebook
```

---

## Usage (Local Validation & Packaging)

```bash
# 1. Run strict ADK + swegemma compilation & prompt safety checks on any agent bundle
python3 scripts/validate_submission.py --bundle agent_v28

# 2. Run local smoke test suite
python3 scripts/test_local_pipeline.py

# 3. Run dry-run paired audit & E_fix4 discriminating task selection
python3 scripts/run_local_benchmark.py --agent-a agent_v28 --agent-b agent_v37 --preset sound20 --dry-run

# 4. Package a clean submission archive (agent.yaml at zip root)
python3 scripts/package_submission.py --agent-dir agent_v28 --output submission_v28.zip
python3 scripts/validate_submission.py --zip submission_v28.zip
```
