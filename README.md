# DASE7506 SQL Repair Agent · Joint v25

## Current results

| Metric | Measured result |
|---|---:|
| Official public test set | **198/240 correct (82.50%)** |
| Prediction plus scoring | **141.21 seconds** |
| Grading database instances | 720; all three instances must pass for a task to count |
| Maximum charged tool calls | 8 per task |
| Runtime API calls / GPU | Not required |

These results belong to the fixed **v25** implementation in this repository, whose runtime configuration is named `v25-fast`. The measurement used Windows, Python 3.12.0, SQLite 3.42.0, SQLGlot 27.29.0, and four official workers pinned to four logical CPUs on separate physical cores. See the [results and reproduction notes](results/README.md) and [benchmark summary](results/benchmark.json).

This is a measurement on the course's public benchmark, not a hidden-test generalization guarantee. Runtime depends on the machine and system load. Compliance with the Linux 2 GiB virtual-address-space limit has not been verified by a full Linux run.

## Overview

The agent repairs SQL through **candidate generation → tool checks → feedback-driven revision → candidate selection**. Given a natural-language question, an imperfect SQL draft, and a public example result, it uses the database schema and actual execution feedback to submit a final query within eight charged tool calls.

The current runtime combines CPU-based rule search, SQL sketch retrieval, and a lightweight learned ranker. Development also explored **DeepSeek teacher distillation and rank-8 LoRA fine-tuning of Qwen3-0.6B**. That was a separate model-based approach: its adapter is not part of v25, and the current 82.50% result must not be attributed to the distilled model. This repository contains only the current implementation and its required assets.

## Agent implementation

```mermaid
flowchart TD
    A[Question, draft SQL, public example] --> B[Check draft, obtain schema and fixed hints]
    B --> C[Joint candidate generation]
    R[Local SQL sketch retrieval] --> C
    C --> D[Official tool checks]
    D --> E[Retain candidates and real feedback]
    E -->|Remaining budget and failure memory| C
    E -->|No public match or a concrete ambiguity| F[Late rule search]
    F --> D
    E --> G[Unified features and hard-negative ranking]
    G --> H[Conservative selection and SQL submission]
```

### 1. Multiple repair branches and SQL sketch retrieval

Joint parses SQL into an abstract syntax tree with SQLGlot and makes structural edits using the observed tables, columns, and relationships. Candidates come from the original draft, official fixed hints, and local, relational, semantic, and scope-repair modules. These modules address column ownership, JOIN conditions, filters, aggregation and grouping, deduplication, ordering, and output columns. The official `repair_hint` tool returns cached suggestions; it does not call a language model at runtime.

Retrieval abstracts schema-specific names and numbers in the question, then combines question tokens, public output columns, and output width to search local SQL sketches in `templates.json`. Token-set similarity identifies neighbors, their support is accumulated by sketch, and the current schema is used to construct candidates or provide ranking features. This uses local structural templates without a vector database.

Implementation: [Joint controller](agent/submission.py), [repair modules](agent/repair/), and [sketch retrieval](agent/repair/sketch.py).

### 2. Real tool feedback and failure memory

The agent checks the original SQL first. Subsequent `check` and `execute` results provide errors, output columns, row counts, and public-example matches that guide candidate revision. Checked candidates and their feedback remain in the episode history for further search and final selection.

To avoid wasting the budget, the system deduplicates normalized SQL and lowers the priority of similar edit patterns that repeatedly fail. These pattern families are search heuristics, not proofs that surface variants such as case changes are semantically equivalent. For restricted simple queries, known results and containment between filter conditions can also rule out checks that cannot match the example. This pruning neither fabricates tool results nor creates additional passing candidates.

Implementation: [feedback_memory.py](agent/feedback_memory.py) and [belief.py](agent/belief.py).

### 3. Checking concrete ambiguities after a public match

Passing one public example does not establish semantic correctness. When the original agent is about to submit or little budget remains, v25 can invoke late rule search:

- If no candidate matches the public example, try a new repair candidate.
- If a candidate already passes, check an alternative only when a concrete ambiguity is detected, its quality exceeds the required margin, and it retains string conditions supported by the question.
- This branch adds at most two `check` calls within the same eight-call total budget and excludes SQL that has already been checked.

The v25 controller coordinates late search with the existing candidate history and remaining tool budget. In the current configuration, `review=true` enables this process. `policy=off` disables a separate optional final quality-based override; **it does not disable the hard-negative selector or late checks**.

Implementation: [joint_plus.py](agent/joint_plus.py) and [peer_rules/](agent/peer_rules/).

### 4. Unified arbitration and hard-negative pairwise ranking

This stage addresses cases where a correct SQL candidate has been generated but is not selected. Final arbitration recomputes a common set of features instead of directly comparing scores from different generation branches. Only candidates that succeeded in a real `check` and matched the public example can replace the incumbent. If none qualify, the original agent's submission is retained.

The ranker uses **94 numerical features**, including table and column validity, JOIN risks, output consistency, counting and grouping intent, filter and ordering consistency, fixed-hint support, and real tool feedback. Its score is:

```text
final_score = unified_base_score / 4
            + sum(learned_weight * feature / training_scale)
```

The added ranker was trained only on real candidates from the 480 official training tasks. Labels come from all three training grading instances. A candidate that passes the public example but fails at least one of those instances is a hard negative, providing supervision that the public example alone cannot supply. There were 156 tasks with both positive and negative candidates, producing **613 positive-negative pairs**.

Training uses pairwise logistic loss with L2 regularization to score correct candidates above incorrect ones. Pair weights are normalized within each task so that tasks with more candidates do not dominate. Nested cross-validation grouped by database selects regularization and the replacement margin before fitting the final ranker on all training tasks. The released weights use **L2=1 and a replacement score margin of 2**.

The incumbent stays in the candidate set and wins ties. Replacements cannot worsen defined risks such as invalid tables or columns, tautological JOINs, ordering conflicts, or duplicate output columns. The weight file contains lightweight numerical parameters. Inference features do not use task IDs, database names, or grading labels, and the additional training grading instances are not exposed to the runtime agent.

Implementation and weights: [joint_selection.py](agent/joint_selection.py) and [selector.json](agent/selector.json). This release includes inference code and fixed weights, not the complete historical training scripts.

## Teacher distillation and LoRA explored during development

This section documents model training that was actually performed during development. **The current v25 runtime does not load this adapter, and the adapter was not converted into the current rules or selector weights.** Only a method summary is included; old models and experiment directories are excluded from this release.

### Teacher generation and execution-based filtering

DeepSeek's historical API alias `deepseek-flash` was used to generate repaired SQL for all **480 official training tasks**. Teacher inputs contained the question, schema, imperfect draft, and real tool feedback, plus previously checked candidates when available. Reference answers, validation tasks, and test tasks were not sent to the teacher. The experiment used that API alias, not DeepSeek R1. Because the alias is mutable, returned model names and request timestamps were recorded during development.

Alongside SQL, the teacher supplied short annotations covering the counted entity, grouping, row filters, group filters, joins, and deduplication. Generated SQL was checked locally against all three training instances and then subjected to conservative clause and ambiguity checks. Teacher outputs were not accepted as labels without verification. In total, 418 tasks obtained accepted teacher answers.

### Student training and rehearsal

The student was **Qwen3-0.6B** with a frozen base model. Only the LoRA A/B matrices of `q_proj` and `v_proj` in the last eight layers were trained: `rank=8`, `alpha=16`, and 327,680 trainable parameters. Teacher examples were mixed with previously verified repair examples, yielding **650 examples: 441 teacher examples and 209 rehearsal examples**, covering 454 training tasks across 118 databases.

Rehearsal examples covered removing unnecessary JOINs, correcting column ownership, and retaining filters to reduce forgetting during continued training. Two objectives were compared on the same SQL data:

- **SQL SFT:** supervised generation of verified repaired SQL.
- **SQL SFT with an auxiliary semantic-plan loss:** an additional loss with weight 0.15 on the teacher's short annotations, intended to help distinguish counted entities, grouping, and filters.

The student did not train on the teacher's raw long reasoning traces. Both runs used the same rank, SQL examples, batch order, and number of updates. The official validation set was used for model selection; validation and test labels were not used for training. Execution checks validate SQL results on the supplied instances but do not prove that the teacher's semantic annotations are correct.

Audited counts, training settings, and hashes of historical evidence are available in the [distillation development summary](provenance/distillation-summary.json). These are historical training records, not an ablation explaining the current 198/240 result. This repository does not include a complete training reproduction package for that earlier model-based approach.

## Repository layout

```text
agent/
  entrypoint.py          # Recommended official create_agent entry point
  v25.json               # Fixed settings: memory=true, review=true, policy=off
  joint_plus.py          # Main v25 controller
  joint_selection.py     # Unified arbitration and lightweight ranking
  selector.json          # Trained hard-negative selector weights
  repair/                # Joint repair modules and existing training assets
  peer_rules/            # Attributed late-search rule modules
scripts/
  run.py                 # Run official prediction and scoring
  cpu_topology.py        # Select up to four CPUs on separate physical cores
  smoke.py               # Installation check on the first two TRAIN tasks
  check_release.py       # Hash, syntax, and common secret-signature checks
results/                 # Aggregate metrics and packaging audits, no test answers
provenance/              # Source attribution, earlier snapshots, and hashes
requirements.txt
SHA256SUMS.json
```

`agent/submission.py` is an internal module of the author's Joint implementation. Use **`agent/entrypoint.py`** to run this release. The experimental `plus-config.json` is excluded to prevent accidentally loading a different policy.

## Installation

Use Python **3.11 or 3.12** on Windows or Linux. Run the commands below from the repository root.

Download and extract the complete official student package from the [course project page](https://xudongwu-0.github.io/courses/dase7506/mp3/). Locate the directory containing `mp3_sql/`. This repository does not redistribute the course framework, task bank, databases, or grading references.

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/check_release.py

# Replace this with the extracted official package directory containing mp3_sql/.
$package = 'C:/path/to/MP3_SQL_student_package'
.\.venv\Scripts\python.exe scripts/smoke.py --package-dir $package
```

Linux:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/check_release.py
.venv/bin/python scripts/smoke.py --package-dir /path/to/MP3_SQL_student_package
```

The dependencies are SQLGlot for SQL parsing and psutil for CPU affinity. PyTorch, Transformers, and PEFT are not required by this runtime.

## Running the agent

Full validation prediction and scoring in Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe scripts/run.py `
  --package-dir $package --split validation --out outputs/validation-v25
```

Linux:

```bash
.venv/bin/python scripts/run.py \
  --package-dir /path/to/MP3_SQL_student_package \
  --split validation --out outputs/validation-v25
```

The required `--split` argument accepts `train`, `validation`, or `test`. To run the full official test set:

```powershell
.\.venv\Scripts\python.exe scripts/run.py `
  --package-dir $package --split test --out outputs/test-v25
```

The output directory must not already exist, protecting previous results. A test run produces `test.json`, `test-score.json`, and `runtime.json`. The first two files are generated by the unchanged official predictor and scorer; use the complete original files for course submission. The aggregate `results/benchmark.json` in this repository is not a substitute for the official score JSON.

On Windows, the launcher invokes the base Python executable associated with the virtual environment and supplies the same environment's dependency paths to reduce SQL worker startup overhead. On Linux, it sets an inherited 2 GiB `RLIMIT_AS` limit. Implementing this limit does not establish that a full Linux resource evaluation has passed.

The reported runtime below 180 seconds is for 240 test tasks, not 480 training tasks. Packaging used training-only checks; no new test evaluation or parameter selection was performed. Documentation updates do not change the agent, weights, SQL behavior, or reported evaluation results.

## Project authorship and release scope

The Joint foundation is the repository author's own implementation, originally developed on another computer and subsequently continued in this workspace. The current release combines that foundation with the later feedback-memory, candidate-selection, and runtime work described above. References to an earlier source snapshot in the provenance records describe version history, not third-party authorship of Joint.

This repository contains the current v25 implementation, required assets, and reproducibility records. Earlier LoRA adapters, unrelated experimental entry points, course data, credentials, and historical per-task predictions are excluded. Component-level code attribution is recorded separately in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Related work and technical references

The following papers provide methodological context for the techniques used or explored in this project. The connections below do not claim that the project reproduced each paper's algorithm or that every paper was consulted during the original implementation. These references also do not replace component-level source attribution.

| Reference | Connection to this project |
|---|---|
| Yao et al., [ReAct: Synergizing Reasoning and Acting in Language Models](https://arxiv.org/abs/2210.03629) (2023) | Context for interleaving decisions, tool actions, and observations. v25 uses a programmed controller rather than a live LLM generating ReAct reasoning traces. |
| Wang et al., [Robust Text-to-SQL Generation with Execution-Guided Decoding](https://arxiv.org/abs/1807.03100) (2018) | Context for using SQL execution to reject faulty candidates. This agent checks complete candidate queries under a tool budget rather than executing partial programs during neural decoding. |
| Madaan et al., [Self-Refine: Iterative Refinement with Self-Feedback](https://arxiv.org/abs/2303.17651) (2023) | Related work on iterative feedback and revision. Here, the repair loop uses actual SQL tool observations rather than an LLM serving as its own feedback provider. |
| Burges et al., [Learning to Rank using Gradient Descent](https://www.microsoft.com/en-us/research/publication/learning-to-rank-using-gradient-descent/) (2005) | Background for pairwise probabilistic ranking. The added selector uses a regularized linear residual with a pairwise logistic loss; it is not a reproduction of the paper's neural RankNet experiments. |
| Kim and Rush, [Sequence-Level Knowledge Distillation](https://arxiv.org/abs/1606.07947) (2016) | Related work for the earlier teacher-to-student experiment. Verified teacher-generated SQL sequences serve as hard training targets; this project did not reproduce the paper's machine-translation experiments or use teacher probability distributions. |
| Hu et al., [LoRA: Low-Rank Adaptation of Large Language Models](https://arxiv.org/abs/2106.09685) (2021) | The parameter-efficient adaptation method used in the earlier Qwen3-0.6B experiment: freeze base weights and train low-rank A/B matrices. That adapter is not used by the current v25 runtime. |

Software projects actually used include [SQLGlot](https://github.com/tobymao/sqlglot) for the current SQL parser and AST transformations, and [Hugging Face PEFT](https://github.com/huggingface/peft) for the historical LoRA implementation. PEFT is not a dependency of the current CPU-only release.
