# Beyond Prompt Bloat: Seven Mechanistic Failure Modes, Parser Hazards, and Hardware-Calibrated Thinking Budgets in Gemma 4 Autonomous Coding Agents

**Subtitle:** A 21-Submission Controlled Leaderboard Ablation Study and Open-Source Paired Evaluation Suite for Resource-Bounded Agentic Software Engineering

---

## Abstract

Deploying open-weights language models as autonomous software engineering (SWE) agents under strict budgets ($B \le 28$ tool calls, $T \le 8\text{ min/task}$, $12\text{ h}$ total wall-clock across $\approx 120$ hidden tasks on $4\times\text{NVIDIA L4}$ GPUs at TP=4) exposes a sharp divergence between conventional prompt engineering intuition and actual system performance. Through a longitudinal study spanning **21 scored, timestamped leaderboard submissions** (`57125106`–`58172914`, plus queued `v35` `58208609`) in *Google – The Gemma 4 Developer Agent Competition* (`gemma-4-31b-it-qat-w4a16-ct`), cross-validated against calibrated multi-run $4\times\text{L4}$ cohorts (`N=111`, `127`, `157`, and `165`), we demonstrate that resolution rate is governed by **seven mechanistic laws** coupling `<|channel>thought` reasoning dynamics, vLLM 0.19.1 `gemma4` parsers, and the `swegemma` / Google ADK 1.36.1 harness:

1. **ADK Regex Template Injection (`{[\w]+}`):** Unescaped braces in `prompts/system.md` trigger `inject_session_state` failures or mutate prompts (`v17`, `5,724 B`: $0.18 \to 0.15$).
2. **Instruction-Bloat & Pre-Edit Latency Collapse (`v14`–`v34`):** Expanding a prompt from $5.46\text{ KB}$ (`v14`, $0.18$) to $9.00\text{ KB}$ (`v15`, $0.10$) drops resolution by **44.4%**. Similarly, adding pre-edit caller/sibling reads and edge-case checks (`v34`: $0.15$; calibrated `v3/p024`: $51.7/127$ at $291\text{ s/task}$) underperforms concise fast-action prompting (`budget_fit v1`: $56.3/127$ at $241\text{ s/task}$; `v35`: $4,785\text{ B}$).
3. **14,336-Token Compaction Cliff & `max_output_tokens` Trap:** Pre-edit test reads exceed `token_threshold=14336`, invoking `LlmEventSummarizer` at `temperature: 1.0` (`v21` $0.17 \to$ `v22` $0.13 \to$ `v23` $0.17$), while `max_output_tokens > 18,432` lowers vLLM's $32,768$-token input ceiling below $14,336$ (`max_output_tokens: 8192` eliminates `ContextWindowExceededError` deaths).
4. **`gemma4_tool_parser.py` Parser Loops, Numbering Leaks, and Native Sampling:** Tracking `[call N/28]` in thoughts leaks numbered keys (`1.command`) into `_split_top_level()` (`v30`: $0.18 \to 0.13$). In vLLM 0.19.1, `_parse_gemma4_array()` enters an infinite loop on JSON-quoted array arguments containing `]` and unescaped backticks corrupt `<|"|>` delimiters; furthermore, while single 58-task public draws exhibit heterogeneous-task variance (`0.13`–`0.18`), paired 111–129 task evaluations show native thinking sampling (`temp=1.0, top_p=0.95, top_k=64`) lifts resolved rate ($+1.8\text{ to }+2.3\text{ pp}$) over greedy-near `T=0.2`–`0.3` by escaping W4A16 `<thought>` mode collapse.
5. **`swegemma` Harness, Wheel-Shadowing & Exit-Code Couplings:** Raising `max_tool_calls` to $34$ (`v31`: $0.15$) delays `budget_warning` to Call 24; `timeout_seconds: 60` clips verification; bare `pytest` can resolve installed `site-packages` (`rich`) over `/workspace` instead of `python3 -m pytest`; piping `pytest | tail` masks failure exit code `1` as `0`; and `submit_patch()` runs `git add -N .`, staging untracked `/workspace` files.
6. **AST Code-Graph `async def` Defect & `agent_runner.py` Prompt Injection:** Enabling `get_code_neighbors`, `search_similar_code`, and `get_code_subgraph` in `agent.yaml` (`v18`: $0.15$; `v32`: $0.17$) causes `build_agent_prompt()` to inject `## Code Intelligence Tools` directing navigation toward pre-built graphs that omit `ast.AsyncFunctionDef` ($0\%$ `async def` coverage); declaring only the 6 core tools (`v14`, `v29`, `v34`, `v35`) cleanly suppresses both injection and schema overhead.
7. **$4\times\text{L4}$ Decode Law (`tb=2048, keep=true`) vs. TP=4 LoRA & Tool-Skill Overhead:** Capping `thinking_budget: 2048` with `include_thoughts: true` trims 120-task runtime from $9.1\text{ h}$ to **$8.7\text{ h}$**, cuts over-cap timeouts (`7` vs. `11 / 127` in `sweeps`, `2` vs. `10` in FreshSWE), and reaches **$56.3 \pm 1.5 / 127$** ($54 / 165$ OOD), whereas thought stripping (`include_thoughts: false`) inflates per-task time to $364\text{ s}$ ($12.9\text{ h} > 12\text{ h}$) and drops accuracy to **$47.0 \pm 3.0 / 127$**, TP=4 LoRA adds **$+16.3\% / +10.9\%$ decode slowdown**, and multi-step `ADK` skills (`v9`/`v10`) cut resolve rate by $-3.8\text{ to }-6.4\text{ pp}$ (`p=0.0309`).

We release a CPU-reproducible **Paired Evaluation & 22-Rule Static Hazard Suite** (`paper_track_notebook.ipynb` and `run_local_benchmark.py`).

---

## 1. Introduction

Autonomous coding benchmarks such as SWE-bench Verified evaluate whether a language model can localize a repository defect, synthesize a minimal patch, and verify its fix autonomously. Deploying **Gemma 4 31B IT QAT (`gemma-4-31b-it-qat-w4a16-ct`)** in the *Gemma 4 Developer Agent Competition* operates under a coupled hardware-and-step budget: sequential evaluation over $\approx 120$ hidden tasks within a **12-hour global wall-clock limit** ($\approx 352\text{ s/task}$ including sandbox setup) on $4\times\text{NVIDIA L4}$ GPUs serving **vLLM 0.19.1** (`tensor_parallel_size=4`, `max_model_len=32768`, `dtype=bfloat16`) and **Google ADK 1.36.1** (`swegemma 0.2.11`).

Across **21 scored submissions** (`57125106`–`58172914`, plus queued `v35` `58208609`) on the 58-task public split (each task worth $1/58 \approx 0.01724$, displayed as $\lfloor 100k/58 \rfloor / 100$), intuitive interventions—verbose rubrics, mandatory pre-edit test or sibling reading, self-kept turn counters, raw `<|"|>` syntax rules, and high-variance single-run expectations on small $N=58$ draws—frequently inverted expectations. We audited the source code of all three stack layers:
1. **Orchestration & Grading (`google-adk 1.36.1` & `swegemma 0.2.11`):** Regex instruction templating (`inject_session_state`), event compaction (`EventsCompactionConfig`), budget warnings, and patch harvesting (`verification.py`).
2. **Inference & Parsing (`vllm 0.19.1`):** Interaction of `gemma4_reasoning_parser.py` and `gemma4_tool_parser.py` with `ThinkingTokenBudgetLogitsProcessor` and TP=4 LoRA routing.
3. **Repository & Indexer Layer:** Lexical alignment between problem statements and gold patches across `fastapi`, `rich`, `requests`, and `httpx`, and AST code-graph coverage.

---

## 2. Mechanistic Audit of the Gemma 4 SWE Stack: Seven Governing Laws

### 2.1 Law 1: ADK Regex State Injection (`{[\w]+}`)
In `google/adk/utils/instructions_utils.py`, `inject_session_state` scans `instruction` at runtime and replaces any substring matching `\{+[^{}]*}+` (when the inner token satisfies `isidentifier()`) with `session.state[var_name]`.
- **Mechanism:** Python f-string examples or placeholders like `{var}` in `prompts/system.md` raise a `KeyError` before Turn 1—or, if suffixed with `?` (`{problem_description?}`, tested in `Agent v17`, ref `57372878`), mutate the prompt and drop resolution from **`0.18` (11/58) to `0.15` (9/58)**. Production ADK prompts must obey a strict **Zero-Brace Invariant** (`0` occurrences of `{` or `}`).

### 2.2 Law 2: Prompt Bloat, Pre-Edit Detour Latency, and the Call-12 Edit Horizon
On $4\times\text{L4}$ TP=4, `gemma-4-31b-it-qat-w4a16-ct` decodes at **$34.4\text{--}40.1\text{ tok/s}$** ($c=1$; $31.8\text{ tok/s}$ at $c=8$). Under an 8-minute ($480\text{ s}$) task cap, the agent has $\approx 11,000$ total output tokens across all turns.
- **Prompt Bloat (`v14` $\to$ `v15` $\to$ `v16`):** Expanding our `0.18` baseline (`Agent v14`, $5,463\text{ B}$) into a $9,000\text{-byte}$ rubric (`Agent v15`, ref `57250391`) induced meta-compliance overthinking, collapsing the leaderboard score by **44.4% (`0.18` $\to$ `0.10`, 6/58)**. Conversely, a bare $3,240\text{-byte}$ skeleton without edit fallbacks (`Agent v16`, ref `57332546`) scored **`0.13` (8/58)**.
- **Call-12 Edit Horizon (`v19` vs. `v20`):** Across $127$-task traces, median first-edit turn is **Call 8** for resolved tasks vs. **Call 14.5** for failed tasks ($>87\%$ fail if unedited by Call 12). Tightening the mandatory edit deadline to Call 10 (`Agent v19`, ref `57542722`) dropped resolution to **`0.15` (9/58)** because multi-file bugs need 6–8 reads; restoring Call 12 (`Agent v20`, ref `57576349`) recovered **`0.17` (10/58)**.
- **Pre-Edit Detours & Verification Bloat (`v34` vs. `v35`):** `Agent v34` (`5,401 B`, ref `58172914`) added mandatory pre-edit caller/sibling reads and extra post-edit edge-case checks, dropping to **`0.15` (9/58)**. This directly matches calibrated $4\times\text{L4}$ virtual-clock sweeps comparing fast direct-edit prompting (`budget_fit v1`: **$56.3 \pm 1.5 / 127$**, `241 s/task`, `7` over cap, `8.7 h`) against pre-edit/reproduce-first variants (`v3`/`p024`: `51.7 ± 2.1 / 127`, `291 s/task`, `19` over cap, `10.4 h`; `v4` reproduce-first: `53.0 ± 1.0 / 127`, `260 s/task`, `12` over cap). `Agent v35` ($4,785\text{ B}$) eliminates pre-edit detours and thought code echoing (`"Never echo or summarize code you just read"`).

### 2.3 Law 3: The 14,336-Token ADK Compaction Cliff & `max_output_tokens` Trap
The scorer sets `EventsCompactionConfig(compaction_interval=15, overlap_size=2, token_threshold=14336, event_retention_size=5)`.
- **Lossy Compaction (`v21` $\to$ `v22` $\to$ `v23`):** Exceeding $14,336$ prompt tokens triggers `LlmEventSummarizer` (`temperature: 1.0`), compressing prior `read_file` outputs into prose and erasing exact line numbers and indentation required by `edit_file`. Instructing the agent to read test files before editing (`Agent v22`, ref `57664836`) pushed trajectories past $14,336$ tokens and dropped our score from **`0.17` (`v21`) to `0.13` (`v22`, 8/58)**; stripping pre-edit test reads (`Agent v23`, ref `57717516`) restored **`0.17` (10/58)**.
- **Input-Budget Coupling:** Because vLLM enforces $\text{input\_tokens} + \text{max\_output\_tokens} \le 32,768$, effective input capacity is $C_{\text{max}} = 32,768 - \text{max\_output\_tokens}$. Setting `max_output_tokens: 24576` leaves $C_{\text{max}} = 8,192 < 14,336$, causing hard context-overflow errors *before* compaction can fire. Setting `max_output_tokens: 8192` ($C_{\text{max}} = 24,576 > 14,336$) is mandatory.

### 2.4 Law 4: `gemma4_tool_parser.py` Infinite Loops, Numbering Leaks, and Sampling vs. $N=58$ Variance
In vLLM 0.19.1, `vllm/tool_parsers/gemma4_tool_parser.py` parses `<|tool_call>call:name{k:<|"|>v<|"|>}<tool_call|>` via `_split_top_level()`, `_parse_gemma4_args()`, `_parse_gemma4_array()`, and `STRING_DELIM = '<|"|>'`.
- **The Numbering Leak (`Agent v30`, ref `58041251`):** Adding a single rule to our `0.18` `Agent v29` baseline—*`Start every thought with [call N/28 | edited: yes|no]`*—dropped our leaderboard score from **`0.18` (11/58) to `0.13` (8/58)**. Numbered tokens (`1.`, `2.`) in thoughts prime the model to emit `<|tool_call>call:run_command{1.command:<|"|>git grep...<|"|>}<tool_call|>`. `_parse_gemma4_args()` scans up to `:`, extracting key `"1.command"` instead of `"command"`, which ADK rejects (`"mandatory input parameters {'command'} are not present"`).
- **Infinite Array Loop & `<|"|>` Delimiter Collapse (`v24`–`v28`, `v31`):** Inspecting vendored vLLM 0.19.1 `_parse_gemma4_array()` reveals a bare-value scanning loop (`while i < n and arr_str[i] not in (",", "]"): i += 1`) that fails to advance `i` when encountering `]` inside JSON-quoted array arguments, causing an infinite CPU hang. Separately, across $2,515$ `edit_file` calls in $1,140$ trajectories, **$29.3\%$ ($738/2,515$)** failed with missing arguments (`28.2%` missing `old_string`) when multiline quotes or backticks prevented `<|"|>` closure, while mentioning raw `<|"|>` tokens in `system.md` (`Agent v31`, ref `58092014`) degraded resolution to **`0.15`**. Forbidding list/array arguments and raw backticks around code/commands while providing a 2-failure Python quoted heredoc fallback cleanly bypasses both parser defects.
- **Sampling Strategy & $N=58$ LB Stochastic Noise:** Early small-sample LB draws exhibited substantial stochastic spread—even between **byte-identical** bundles (`Agent v26`, `temp=1.0, top_k=64`: **`0.18`** on `57807565` vs. **`0.13`** on `57889987`, SHA-256 `9adab8c0...`; community 11-draw census for unchanged `Budget-Fit`: `10.0 ± 1.0 / 58`), consistent with heterogeneous-task variance (`MDE ≈ 21.5 pp` at $N=58$). In contrast, paired full-cohort evaluations (`N=111` Dev and `N=129` Public) establish that Gemma 4's native RL-aligned thinking distribution (`temperature: 1.0, top_p: 0.95, top_k: 64`) raises resolved rate (**$49/111 = 44.1\%$ vs. $47/111 = 42.3\%$**, $+1.8\text{ pp}$; and **$39.5\%$ vs. $37.2\%$**, $+2.3\text{ pp}$) over greedy-near `T=0.2`–`0.3` once `max_output_tokens: 8192` and parser recovery are enabled (`Agent v35`).

### 2.5 Law 5: `swegemma` Harness Couplings (`budget_warning`, `timeout_seconds`, Wheel-Shadowing, and Exit-Code Loss)
Auditing `swegemma 0.2.11` and sandbox runtime behavior revealed four critical harness couplings:
1. **`budget_warning` (`max_tool_calls - 10`):** The harness injects `"Only N tool call(s) remaining"` starting at call $\text{max\_tool\_calls} - 10$. Raising `max_tool_calls` from $28$ to $34$ in `Agent v31` (`58092014`, `0.15`) delayed this warning from Call 18 to Call 24, after slow tasks had already hit the 8-minute wall-clock timeout.
2. **Shared `timeout_seconds` in `verification.py`:** `SubprocessManager` shares `timeout_seconds` between agent commands and test grading. Lowering `timeout_seconds` from $240\text{ s}$ to $60\text{ s}$ in `Agent v31` clipped `requests` test suites ($\sim 100\text{ s}$). Keeping `timeout_seconds: 240` while wrapping verification in `timeout 120` prevents hangs safely.
3. **`python3 -m pytest` Shadowing & Pipe Exit-Code Masking:** Invoking bare `pytest` resolves installed `site-packages` over `/workspace` (causing 27 of 30 `rich` tasks to pass unfixed during agent verification), whereas `python3 -m pytest` imports from `/workspace` first. Likewise, `timeout 120 python3 -m pytest ... | tail -n 20` returns `tail`'s exit code `0` even on test failure; redirecting `> /tmp/t.log 2>&1; rc=$?; tail -n 20 /tmp/t.log; exit $rc` preserves true test outcomes.
4. **`submit_patch()` Staging (`git add -N .`):** `submit_patch()` runs `git add -N . && git diff HEAD`, staging untracked `/workspace` files into the graded patch, while `edit_file`/`write_file` reject `/tmp`. Scratch helpers must run solely via `run_command` inside `/tmp`, verified with `git status --short && git diff --stat`.

### 2.6 Law 6: AST Code-Graph `async def` 0%-Indexing Defect & Prompt Injection
Enabling the three code-graph tools (`get_code_neighbors`, `get_code_subgraph`, `search_similar_code`) in `agent.yaml` (`Agent v18` `57446775`: **`0.15`**, `Agent v32` `58135954`: **`0.17`**) causes `swegemma.harness.agent_runner.build_agent_prompt()` to detect those tool declarations and inject `## Code Intelligence Tools: ... Use these tools for fast, targeted navigation` into the user prompt whenever graph files exist—actively contradicting prompt-level bans while adding schema tokens. Meanwhile, across all 129 repository snapshots, the AST indexer visits `ast.FunctionDef` and `ast.ClassDef` but omits `ast.AsyncFunctionDef` ($0\%$ `async def` functions indexed), leaving `async def` FastAPI routes isolated. Omitting all three tools from `agent.yaml` (6-tool configs `v14`, `v29`, `v34`, `v35`) cleanly suppresses both the prompt injection and schema bloat.

### 2.7 Law 7: The $4\times\text{L4}$ Decode Law (`tb=2048, keep=true`) vs. TP=4 LoRA & Tool-Skill Overhead
1. **`thinking_budget: 2048` vs. `4096`:** Capping `thinking_budget: 2048` with `include_thoughts: true` (`28` calls, `8` min) cuts over-cap tasks (`7` vs. `11 / 127` in calibrated virtual-clock $4\times\text{L4}$ sweeps, and `2` vs. `10` timeouts on FreshSWE), reduces 120-task runtime from $9.1\text{ h}$ to **$8.7\text{ h}$** (`241 s/task`), and achieves **$56.3 \pm 1.5 / 127$** public and **$54 / 165$** held-out OOD.
2. **`include_thoughts: true` (`keep`) vs. `false` (`strip`):** Stripping prior thoughts forces re-derivation on every turn, inflating per-task time to $364\text{ s}$ ($12.9\text{ h} > 12\text{ h}$ wall limit; $53 / 127$ over cap) and dropping resolution from $54.7\text{--}56.3 / 127$ to **$47.0 \pm 3.0 / 127$** (corroborated independently on FreshSWE where stripping thoughts slowed runs $+19\%$ and raised timeouts $3 \to 15$).
3. **TP=4 LoRA & Multi-Step Skill Overhead:** In vLLM 0.19.1, `Gemma4ForConditionalGeneration` sets `fully_sharded_loras=False` at TP=4, adding an all-gather across 410 linear modules ($+4.1\text{ ms/tok}$, **$+16.3\%$ at $c=1$ and $+10.9\%$ at $c=8$** on $4\times\text{L4}$, pushing 127-task projected runtime to $10.3\text{ h}$ and resolution to $51.0 \pm 1.7 / 127$ vs. $54.7\text{--}56.3 / 127$ base). Similarly, multi-step `ADK` skills (`v9`/`v10` paired ablations) hurt resolution by **$-3.8\text{ to }-6.4\text{ pp}$** (`p=0.0309`), and keeping `edit_file`/`write_file` outperforms heredoc-only (`47` vs. `45 / 111`, `+1.8 pp`).

---

## 3. Experiments & Empirical Results

### 3.1 Controlled Longitudinal Leaderboard Ablation (21 Scored + v35 Queued)

Table 1 reports our chronological ledger of all **21 scored** official Kaggle submissions (`57125106`–`58172914`, plus queued `v35` `58208609`) on the 58-task public split, with exact byte sizes measured from each archived agent bundle.

| Sub ID | Date | Agent | Prompt | Config / Architectural Variable Tested | Score | Solved |
| :--- | :--- | :--- | :---: | :--- | :---: | :---: |
| `57125106` | 10-13 | **v14** | 5,463 B | 6 tools, Call-12 deadline, `temp=0.2, tb=4096, timeout=240s` | **`0.18`** | **11/58** |
| `57250391` | 10-16 | **v15** | 9,000 B | Verbose rubric (+65% prompt bloat), 6 tools, `temp=0.2` (**Law 2**) | `0.10` | 6/58 |
| `57332546` | 10-18 | **v16** | 3,240 B | Minimalist skeleton without edit-recovery fallbacks, 6 tools | `0.13` | 8/58 |
| `57372878` | 10-19 | **v17** | 5,724 B | Added `{problem_description?}` ADK template token (**Law 1**) | `0.15` | 9/58 |
| `57446775` | 10-20 | **v18** | 6,323 B | 9 tools (3 AST graph tools active), `temp=0.2` (**Law 6**) | `0.15` | 9/58 |
| `57499896` | 10-21 | **v14-Re** | 5,463 B | Byte-identical replay of **v14** (`temp=0.2` stability check) | **`0.18`** | **11/58** |
| `57542722` | 10-23 | **v19** | 5,891 B | Aggressive **Call-10** edit deadline vs. Call-12 (**Law 2**) | `0.15` | 9/58 |
| `57576349` | 10-24 | **v20** | 5,783 B | Restored **Call-12** deadline + Python Heredoc fallback | **`0.17`** | **10/58** |
| `57628648` | 10-25 | **v21** | 6,140 B | Batched `git grep` + `git ls-files` + Call-12 | **`0.17`** | **10/58** |
| `57664836` | 10-26 | **v22** | 6,220 B | Mandatory pre-edit test-file reads (**$>14.3\text{k}$ compaction, Law 3**) | `0.13` | 8/58 |
| `57717516` | 10-28 | **v23** | 5,708 B | Stripped pre-edit test reads ($<6\text{k}$ context) + Heredoc (**Law 3**) | **`0.17`** | **10/58** |
| `57754106` | 10-29 | **v24** | 3,240 B | High-temp sampling (`temp=1.0, top_p=0.95, top_k=64, timeout=240s`) | **`0.17`** | **10/58** |
| `57807565` | 10-30 | **v26** | 4,076 B | `temp=1.0, top_k=64, timeout=300s` + Heredoc (Draw 1) | **`0.18`** | **11/58** |
| `57845251` | 10-31 | **v27** | 4,368 B | `temp=1.0, top_k=64` + line-slice fallback `lines[S-1:E]` | `0.13` | 8/58 |
| `57889987` | 11-02 | **v26-Re** | 4,076 B | **Byte-identical replay of v26 (`9adab8c0...`, $N=58$ variance, Law 4)** | `0.13` | 8/58 |
| `57948292` | 11-03 | **v28** | 5,463 B | Restored **v14** prompt + **`temp=0.2`** + `timeout=300s` | **`0.17`** | **10/58** |
| `58004547` | 11-05 | **v29** | 5,476 B | **`temp=0.2`** + filtered `git grep` (`:!tests/*`) + `timeout 30` guard | **`0.18`** | **11/58** |
| `58041251` | 11-06 | **v30** | 6,486 B | Added `[call N/28]` thought prefix (**`1.command` parser leak, Law 4**) | `0.13` | 8/58 |
| `58092014` | 11-07 | **v31** | 5,779 B | 5 tools (no `write_file`), `<|"|>` rules, `timeout=60s, calls=34` (**Law 5**) | `0.15` | 9/58 |
| `58135954` | 11-08 | **v32** | 7,283 B | `tb=2048, keep=true, temp=0.2, calls=28, timeout=240s`, **9 tools + 7.3 KB bloat** | `0.17` | 10/58 |
| `58172914` | 11-09 | **v34** | 5,401 B | Lean 6-tool + `tb=2048, keep=true, temp=0.2` + **pre-edit caller/edge-case detour (Law 2)** | `0.15` | 9/58 |
| `58208609` | 11-10 | **v35** | 4,785 B | **Zero-restate 6-tool (`T=1.0, top_k=64, tb=2048, max_out=8192`), `py -m pytest` + `$rc` guard, 0 arrays/backticks** | *Pending* | *Pending* |

*(Initial exploratory submissions `56504217`–`57075332` preceded the controlled v14 series.)*

### 3.2 Cross-Validation Across Independent Trajectory Cohorts
Table 2 synthesizes our leaderboard ablations with multi-run $4\times\text{L4}$ calibrated studies across the competition ecosystem:

| Mechanistic Factor | Cohort / Sample Size | Measured Effect Size & Mechanism |
| :--- | :--- | :--- |
| **Native Sampling (`T=1.0, top_k=64`) vs. Low-$T$** | Paired $N=111$ (`S1`), $N=129$ Public, & $N=58$ LB draws | Paired $N=111$ (`49` vs. `47`, **`+1.8 pp`**) and $N=129$ (**`39.5%` vs. `37.2%`**, **`+2.3 pp`**) favor `T=1.0, top_k=64`; single $N=58$ LB draws show high spread (`0.13`–`0.18`; `MDE ≈ 21.5 pp`). |
| **Pre-Edit Detours vs. Fast Direct Action** | Calibrated $4\times\text{L4}$ ($3\times 127$) & LB (`v34`) | Fast direct prompt (`budget_fit v1`: **$56.3 \pm 1.5 / 127$**, `241 s`, `7` over cap) beats pre-edit/reproduce-first (`v3`/`p024`: `51.7 ± 2.1 / 127`, `291 s`, `19` over cap; `v4`: `53.0 ± 1.0 / 127`); our `v34` detour scored `0.15` (`9/58`). |
| **`thinking_budget: 2048` vs. `4096`** | Calibrated $4\times\text{L4}$ ($3\times 127$ pub + held-out $165$) | **$56.3 \pm 1.5 / 127$** (`8.7 h`, `7` over cap) vs. **$54.7 \pm 3.1 / 127$** (`9.1 h`, `11` over cap); **$54/165$** held-out OOD. |
| **`include_thoughts: true` vs. `false`** | Calibrated $4\times\text{L4}$ ($3\times 127$ pub) & FreshSWE | `keep`: **$54.7\text{--}56.3 / 127$** (`8.7–9.1 h`) vs. `strip`: **$47.0 \pm 3.0 / 127$** (`12.9 h`, `53` over cap); timeouts $+5\times$ on FreshSWE (`3 -> 15`). |
| **ADK Compaction & Wheel/Exit-Code Traps** | Ours (`v21/v23` vs. `v22`), `rich` (30), & `exp019` | LB: **$0.17 \to 0.13 \to 0.17$**; bare `pytest` passes `27/30` `rich` tasks unfixed via wheel shadowing; `pytest \| tail` hides exit `1` as `0`. |
| **AST Code-Graph & Multi-Step Skills** | Ours (`v14` vs. `v18`/`v32`) & $N=157$ (`v9`/`v10`) | LB: **$0.18$ (`6` tools) $\to 0.15\text{--}0.17$ (`9` tools)** (`0%` `async def` indexed); multi-step `ADK` skills hurt **$-3.8\text{ to }-6.4\text{ pp}$** (`p=0.0309`). |
| **TP=4 LoRA Route Overhead** | $4\times\text{L4}$ sentinel probe & rank-32 RFT ($3\times 127$) | $+4.1\text{ ms/tok}$ (**$+16.3\%$ at $c=1$ / $+10.9\%$ at $c=8$**, $10.3\text{ h}$ vs. $9.1\text{ h}$); $51.0 \pm 1.7 / 127$ vs. $54.7\text{--}56.3 / 127$ base. |

---

## 4. Open-Source Resource: 22-Rule Static Hazard Verifier & Paired Benchmark Suite

Because heterogeneous-task variance on the 58-task public split yields single-bundle spread $\sigma \approx 1.0\text{--}1.7$ tasks (requiring $\text{MDE} \approx 21.5\text{ pp}$ for 80%-power two-run comparisons), we release a CPU-reproducible toolkit in `paper_track_notebook.ipynb` and `run_local_benchmark.py`:
1. **22-Rule Static ADK, Parser & Budget Verifier:** Audits every bundle across **22 deterministic machine-checked invariants** covering all 7 Laws (`1+4+2+6+5+2+2 = 22`): **(Law 1, 1 rule)** Zero-Brace ADK collision check (`0` `{[\w]+}` matches); **(Law 2, 4 rules)** prompt compactness (`<7,500 B`), no `[call N/28]` state-tracking tax, Call-12 edit deadline, and no pre-edit caller/test detours; **(Law 3, 2 rules)** `<14,336`-token 12-turn compaction safety margin and `max_output_tokens == 8192` ($32,768 - 8,192 = 24,576$ input capacity); **(Law 4, 6 rules)** $\ge 6,144$ payload headroom (`max_output_tokens - thinking_budget`), zero raw `<|"|>` token leakage, explicit raw backtick ban, explicit list/array argument ban (preventing vLLM 0.19.1 `_parse_gemma4_array()` infinite loops), 2-failure `missing parameters` Python heredoc recovery, and validated sampling (`temperature: 1.0, top_p: 0.95, top_k: 64` or `0.2`); **(Law 5, 5 rules)** `max_tool_calls: 28`, `timeout_seconds: 240` + `max_time_minutes: 8`, `python3 -m pytest` (anti-wheel-shadowing), `$rc` exit-code preservation (`> /tmp/t.log 2>&1; rc=$?; tail -n 20 /tmp/t.log; exit $rc`), and `/tmp`-only scratch + `git status --short` hygiene; **(Law 6, 2 rules)** `0` graph tools declared in `agent.yaml`, and prompt-level graph tool ban paired with parallel-implementation (`sync`/`async`) update guard; and **(Law 7, 2 rules)** calibrated decode pairing (`thinking_budget: 2048` and `include_thoughts: true`).
2. **Paired McNemar Power & Telemetry Analyzer:** Reproduces all 21 scored leaderboard records (plus queued `v35`), models heterogeneous-task leaderboard variance, and evaluates paired runs via discordant counts ($b, c$) and exact sign-flip / McNemar tests.

---

## 5. Generalizability & Impact

1. **Fix `vllm/tool_parsers/gemma4_tool_parser.py` Before Serving:** Inference servers (`vllm`, `sglang`) must advance the cursor past `]` inside `_parse_gemma4_array()`, strip leading list numbers from keys in `_parse_gemma4_args()`, and recover `<|tool_call>` blocks when `<channel|>` or `<|"|>` delimiters truncate.
2. **Bounded Per-Turn Thinking with Retained History (`tb=2048, keep=true`) Paired with Native Sampling (`T=1.0, top_k=64`):** Bounding thinking to $2,048$ tokens while retaining history prevents both 4,096-token timeouts and the $+45\%$ latency penalty ($251\text{ s}\to 364\text{ s}$, $12.9\text{ h}$) of thought stripping, while native sampling avoids greedy `<thought>` stagnation on $N=111\text{--}129$ cohorts.
3. **Eliminate Shadowing & Pipe Masking in Agent Verification:** Agent harnesses and prompts must default to `python3 -m pytest` (never bare `pytest`) and preserve true `$rc` exit status instead of piping directly to `tail`/`head`.
4. **Account for TP=4 LoRA All-Gather Costs:** When `fully_sharded_loras=False`, $+16.3\%$ ($c=1$) / $+10.9\%$ ($c=8$) decode slowdown directly shrinks usable turns under wall-clock caps.

---

## 6. References

1. **Jimenez, C. E., et al. (2024).** *SWE-bench: Can Language Models Resolve Real-World GitHub Issues?* ICLR 2024.
2. **Yang, J., et al. (2024).** *SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering.* NeurIPS 2024.
3. **Xia, C. S., et al. (2024).** *Agentless: Demystifying LLM-based Software Engineering Agents.* arXiv:2407.01489.
4. **Cuadron, A., et al. (2025).** *The Danger of Overthinking: Examining the Reasoning-Action Dilemma in Agentic Tasks.* arXiv:2502.08235.
5. **Schulman, J., et al. (2025).** *LoRA Without Regret.* Thinking Machines Lab Technical Report.
6. **Google DeepMind (2026).** *Gemma 4 Technical Report, `gemma-4-31b-it-qat-w4a16-ct`, and `swegemma` / ADK 1.36.1 Harness.*
7. **Gemma 4 Developer Agent Competition Empirical Studies (2026):** Scorer-faithful $4\times\text{L4}$ virtual-clock & Budget-Fit sweeps (`jaydenszeto123`), `_parse_gemma4_array()` infinite-loop proof (*Before Best-of-N*, `aminebrahimzadeh68`), $N=111/157$ noise/selection bias & McNemar power (`kujouriu`), `python -m pytest` wheel-shadowing (`tuxmx1`), exit-code masking (`denpugovkin`), $N=129$ sampling & `max_output_tokens` census (`manurupanm`), ThoughtKeep (`hemantkumarbk`), AST code-graph `async def` audit (`salmans24`), and under-dispersed 58-task analysis (`youdian1s`, `dmitriigluzdov`).
