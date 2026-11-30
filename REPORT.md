# Joint v25: SQL Repair Agent

DASE7506 Mini-project 3 | Student ID: 3036843288 | 30 November 2026

| Official evaluation | Correct / tasks | Accuracy |
| --- | --- | --- |
| Test, three grading instances per task | 198 / 240 | 82.50% |
| Validation, fixed submission configuration | 104 / 120 | 86.67% |

The submitted system is a CPU-only feedback-driven SQL repair agent. It combines the project-authored Joint candidate generator, local SQL sketch retrieval, failure memory, late rule checks, and a lightweight hard-negative selector. It loads no live language model and makes no external API requests during prediction or scoring.

## Submitted configuration and evidence

```text
Entry point: agent/entrypoint.py
Configuration: agent/v25.json
memory=true, review=true, policy=off
Selector weights: agent/selector.json
```

The configuration and all runtime assets are frozen. The validation evaluation was performed after packaging to document this exact configuration, without changing parameters or candidates afterward. The test submission contains the original complete official predictions and score file from the frozen v25 evaluation; the score is not reconstructed from a summary.

Prediction plus scoring on the measured Windows environment took 141.21 seconds for 240 test tasks, using four official workers. The official metric requires success on all three grading instances, giving 720 instance checks. The mean charged tool count was 7.1375 per test task; the maximum budget is eight.

## Scope of the result

This is a self-reported score on the course public benchmark. It is not a hidden-test generalization estimate or instructor certification. The current system did not use test labels to fit the added selector. Earlier development evaluated multiple fixed variants on the public benchmark; these reports do not establish a pristine, never-inspected test protocol for the full development history.

The measured runtime is platform-specific. The Linux launcher implements a 2 GiB virtual-address-space limit, but a complete Linux run under that limit has not been verified. No Linux eligibility certification is claimed.

Earlier experiments used DeepSeek teacher outputs and rank-8 LoRA on Qwen3-0.6B. Those adapters are not loaded by this submission, are not included as runtime assets, and do not explain the reported v25 accuracy. No adapter download is needed to reproduce this entry.

# 1. Feedback loop, context, and retrieval

## Observe, propose, check, retain, select

A fresh agent is created for each task. It first checks or executes the exact original SQL before requesting the fixed repair hints. Schema and real tool feedback expose missing columns, invalid scopes, row counts, result columns, and public-example agreement. The controller then proposes structured repairs using SQLGlot syntax trees and the observed schema.

Candidate branches repair column ownership, relationships, JOIN conditions, filter placement, aggregate expressions, grouping, ordering, deduplication, and output-column order. Official repair hints are cached suggestions shared by the benchmark, not new model completions or trusted reference answers.

Only official tools execute SQL or access the benchmark databases. A proposed candidate must obtain an actual check result before it can count as a public-passing selection candidate. The agent retains earlier candidates and feedback, so a later unsuccessful repair does not discard a useful incumbent. The final action submits one SQL query.

## Memory and the eight-call budget

The episode history provides task-local memory. Normalized SQL deduplication avoids repeated identical checks. Failure-pattern memory lowers the priority of similar edits after repeated failure. For restricted simple predicates, known results and containment can prune checks that cannot match the example. These are search heuristics: they do not invent execution observations or prove general SQL equivalence.

A public-example match does not necessarily stop exploration. When the agent is about to submit or little budget remains, late rule search can propose another check if no public match exists, or if a concrete ambiguity justifies checking an alternative. Alternatives must satisfy quality margins and preserve supported string conditions. Late search adds at most two checks, within the same total budget of eight.

## Structural retrieval

The local sketch index abstracts schema-specific names and numbers. Question tokens, expected output columns, and output width are compared with training-derived sketch entries using token-set similarity. Neighbor support is accumulated by SQL sketch, and schema grounding produces candidates or ranking features. No embedding service, vector database, network access, or runtime answer table is used.

The compact local index, fixed numerical models, schema, and accumulated tool history supply the context. The current loop uses a programmed controller rather than an LLM prompt context. Model context windows and generated-token budgets therefore do not apply.

## Final arbitration

Final arbitration recomputes common features for public-passing candidates from different generation branches. The incumbent remains eligible and wins ties. A replacement must clear a learned score margin without worsening specified risks such as invalid columns, unknown tables, tautological JOINs, ordering conflicts, or duplicate output columns. The policy=off setting disables a separate optional quality override; it does not disable late checks or the hard-negative selector.

# 2. Learning and data provenance

## Hard-negative training for the submitted selector

The added selector used only the 480 official training tasks across 118 databases. The fixed generator produced 1,511 candidates that passed a real public-example check. Each was labeled using all three training grading instances: 351 were hard negatives despite matching the public example. The checked candidate pool covered 452 training tasks with at least one correct candidate.

There were 156 tasks with both positive and negative candidates, giving 613 positive-negative training pairs and 94 numerical features. Features describe SQL structure, schema consistency, question intent, filters, ordering, fixed-hint support, and actual tool observations. Inference features do not use task IDs, database names, or grading labels.

```text
score(SQL) = unified_base_score / 4
           + sum(weight[j] * feature[j] / scale[j])
loss = task-normalized pairwise logistic loss + L2 penalty
```

Nested cross-validation grouped by database selects regularization and the conservative replacement margin. Outer folds measure the added selector, while each inner selection uses only the corresponding outer training databases. The final all-training fit uses L2=1 and replacement margin=2. The released weights and scaling factors are JSON numerical assets. Some outer folds select a no-replacement margin, which is part of the conservative selection procedure.

This evaluates the incremental selector with a fixed foundation. The original Joint models and sketch assets already used official training data, so the outer database holdouts are not an end-to-end unseen-database evaluation. Complete earlier foundation-training logs are not included; retained assets, hashes, and source records describe the reproducible inference system. Selector comparison results and training metadata are supplied in submission-records/.

## Earlier teacher-distillation experiments

A separate development route used the historical DeepSeek API alias deepseek-flash to generate SQL for the 480 training tasks. Accepted SQL was checked against three training instances and mixed with rehearsal examples. That route explored rank-8 LoRA on Qwen3-0.6B. The historical summary records 418 tasks with accepted teacher answers and a 650-example training mixture. These experiments are disclosed for provenance, not as a submitted adapter or a controlled ablation of v25.

## Source and assistance disclosures

Joint is project-authored. Separately, 21 modules under agent/peer_rules/ originate from Selectoup/dase7506-mp3 and retain file-level attribution and source/adaptation hashes. Their integration adjusts imports and connects rule search to the tool-feedback controller. No model weights, predicted answers, or grading references from that repository were copied. THIRD_PARTY_NOTICES.md records the imported component and its license status.

An AI coding assistant assisted development, evaluation tooling, documentation, and packaging. SQLGlot and psutil are external dependencies. Spider-derived course data retain the course NOTICE and CC BY-SA 4.0 attribution; the full task bank and databases are obtained separately, not redistributed in this export. Training-case excerpts in this report are attributed to that course package.

# 3. Controlled ablations and failure cases

Both controlled contrasts use the same fixed Joint candidate pool and unchanged official tool-trace prefixes for all 480 training tasks. Database-grouped nested evaluation is used for the trainable selector. The figures below concern selector development, not the final v25 validation or test score.

| Selector | Correct / 480 | Gained / lost* | Changed SQL |
| --- | --- | --- | --- |
| Original control | 439 (91.46%) | 0 / 0 | 0 |
| Unified scoring | 424 (88.33%) | 2 / 17 | 97 |
| Unified + hard negatives | 440 (91.67%) | 1 / 0 | 6 |

*Gains and losses are relative to the original control. Changed SQL includes changes that preserve correctness.

## Ablation 1: replace original selection with unified scoring

Holding generated and checked candidates fixed, common scoring alone reduced accuracy by 15 tasks. Normalizing branch scores is therefore insufficient: plausible public-passing alternatives can be semantically wrong. The 17 regressions show why a checked incumbent must remain available.

## Ablation 2: add learned hard-negative residual and margin

The learned residual plus conservative replacement margin increased correctness from 424 to 440 on the same pool, with one net gain and no losses relative to the original control. This is a bundled selector change, not an isolated estimate of the loss function alone. The gain over the original control is small; database-cluster bootstrap estimates include zero, so broad generalization improvement is not established.

## Observed failures in the training-only ablation

Filter deletion: for "What is the sport with the most scholarship students?", unified scoring selected a query without WHERE OnScholarship = 'Y'. It passed the public example but failed two grading instances. The original filtered query was already available. This illustrates accidental public-example agreement after losing a required condition.

Column ownership: for captains whose ranks occur in both Cutter and Armed schooner classes, a candidate moved the Class filter from captain to a joined ship table. Its three-instance outcome was [pass, fail, pass]. Similar names and a plausible JOIN can refer to the wrong entity.

Counting the wrong relation: for aircraft names and the number of matches won, a candidate grouped an airport-aircraft relation instead of joining aircraft to match.winning_aircraft. It passed the public example and failed both additional instances. COUNT(*) alone does not identify which events should be counted.

These are observed failures of the ablated selector, not newly diagnosed test cases or a claim that the final model still fails those exact tasks. The corresponding questions, SQL candidates, and training outcomes are retained in training-failure-cases.json. The final system still misses 16 validation and 42 test tasks; this report makes no per-category claim about those remaining test errors.

# 4. Cost, safety, and reproducibility limits

| Measured cost | Test (240 tasks) | Validation (120 tasks) |
| --- | --- | --- |
| Prediction wall time | 69.69 s | 37.23 s |
| Scoring wall time | 71.52 s | 35.34 s |
| Total wall time | 141.21 s | 72.56 s |
| Mean charged tool calls | 7.1375 | 7.15 |
| External API requests / live completions | 0 / 0 | 0 / 0 |

The reference environment used Windows, Python 3.12.0, SQLite 3.42.0, SQLGlot 27.29.0, and psutil 7.2.2. Four official workers were pinned to logical CPUs [0, 2, 4, 6] on separate physical cores. The original official predictor, scorer, tool semantics, execution limits, and dataset were unchanged.

Test resource sampling at 0.2-second intervals measured process-tree peak resident memory of 136,900,608 bytes (130.56 MiB) and peak virtual memory of 106,483,712 bytes (101.55 MiB). Sampled process-tree CPU times were 42.98 seconds for prediction and 17.95 seconds for scoring. Short-lived subprocesses may be missed, so these are sampled measurements, not complete CPU accounting or Linux address-space certification.

Runtime optimization changed process startup and CPU placement. All 240 final test SQL strings, complete prediction objects, and per-question grades matched the original frozen v25; all 480 training prediction objects also matched in the speed audit. The current packaging audit retained 86 runtime files byte-for-byte, replayed 3,935 recorded training actions, and checked two fresh training rollouts. No new test-based accuracy tuning was performed for packaging.

## Prompt-injection and untrusted-content risks

Questions, schema identifiers, tool-returned strings, cached hints, and retrieved sketches are data from outside the controller. They can contain misleading instructions, adversarial identifiers, irrelevant SQL, or semantically deceptive examples. The agent does not treat natural-language instructions in those fields as permission to change its tool policy, read files, contact services, or execute arbitrary Python or shell commands.

The runtime exposes only the official action dictionaries. SQL passes through the official read-only executor and its budget, query-size, and execution restrictions. Real check results, deduplication, schema features, and conservative replacement guards reduce blind acceptance of retrieved or hinted SQL. The agent does not read grading fingerprints or additional evaluation databases during inference. Grading files included as submission evidence are not runtime inputs.

A deterministic controller removes a live-model instruction-following channel but is not a complete semantic defense: crafted content can still manipulate lexical features, trigger poor edits, or cause public-example collisions. No adversarial robustness score is claimed. Suspicious or malformed content must not create synthetic tool success, extra tool calls, or privileged execution.

## Remaining verification boundary

The export is below 16 MiB and requires no base model or adapter. Offline Linux execution is the course target. The supplied launcher enforces 2 GiB RLIMIT_AS on Linux, but a full Linux evaluation remains unverified. Reproduction time can differ with CPU speed and load. The website records self-reported results; only instructor reproduction can establish final eligibility.

# 5. Exact reproduction and artifact map

Extract this source ZIP and the complete official student package from the project page. Run the following from the source export root. PKG must point to the directory containing mp3_sql/. Install dependencies before offline evaluation; no model download or credentials are required. Each output directory must be new.

## Linux (Python 3.12)

```text
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python scripts/check_release.py
.venv/bin/python scripts/check_submission.py
PKG=/path/to/MP3_SQL_student_package
.venv/bin/python scripts/run.py --package-dir "$PKG" \
  --split validation --out reproduced/validation
.venv/bin/python scripts/run.py --package-dir "$PKG" \
  --split test --out reproduced/test
```

## Windows PowerShell (Python 3.12)

```text
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/check_release.py
.\.venv\Scripts\python.exe scripts/check_submission.py
$package = 'C:/path/to/MP3_SQL_student_package'
.\.venv\Scripts\python.exe scripts/run.py `
  --package-dir $package --split test --out reproduced/test
```

scripts/run.py calls the unchanged official predictor with agent/entrypoint.py, agent/v25.json and four workers, then calls the unchanged official scorer. On Linux it sets the address-space limit before those subprocesses. Compare the new test score with 198/240 and inspect all per-question outcomes. Prediction serialization hashes may depend on framework/environment details; do not replace the supplied original score file with an edited summary.

| Path | Purpose |
| --- | --- |
| outputs/test.json | Complete original official predictions and tool traces |
| outputs/test-score.json | Complete unchanged official test score; upload this file |
| REPORT.pdf / REPORT.md | Report and editable text |
| submission-records/ | Validation result, selector training records, ablations, failures |
| SHA256SUMS.json | Original frozen release source and asset hashes |
| SUBMISSION_MANIFEST.json | Additional report/evidence/output hashes |
| SUBMISSION.md | Submission overview and artifact instructions |

## References and attribution

Course specification and data: https://xudongwu-0.github.io/courses/dase7506/mp3/. Source attribution: THIRD_PARTY_NOTICES.md; imported modules: https://github.com/Selectoup/dase7506-mp3. Runtime libraries: https://github.com/tobymao/sqlglot and https://github.com/giampaolo/psutil.

Methodological context: ReAct (arXiv:2210.03629), Execution-Guided Decoding (arXiv:1807.03100), Self-Refine (arXiv:2303.17651), and Burges et al., Learning to Rank using Gradient Descent (ICML 2005). These are not claims of exact reproduction. README.md provides linked references and historical LoRA context.
