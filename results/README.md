# Current results and reproduction scope

| Metric | Measured value |
|---|---:|
| Correct official public test tasks | **198/240** |
| Accuracy | **82.50%** |
| Prediction plus scoring | **141.20802900008857 seconds** |
| Prediction | 69.692145200097 seconds |
| Scoring | 71.51588379999157 seconds |
| Grading database instances | 720 |
| Identical test SQL strings / complete traces relative to original v25 | 240 / 240 |
| Identical training SQL strings / complete traces relative to original v25 | 480 / 480 |
| Measurement date | November 30, 2026, Beijing time |

`benchmark.json` summarizes the frozen v25-fast run on all 240 official test tasks. `original-audit.json` records checks of frozen inputs and saved artifacts in the development workspace. Both files retain their original contents; only their location changed.

## Measurement history

The original v25 prediction and scoring took 216.961099 seconds. The first runtime verification took 189.045926 seconds; that slower record remains in the development workspace. After inspecting CPU topology, a fixed training subset was used to compare CPU placement. The same 48 training tasks took 15.668479 seconds and 14.007874 seconds, respectively, with identical complete traces. CPU placement on four separate physical cores was then fixed before the second and final full timing run, which took 141.208029 seconds. This was not the fastest result selected from repeated runs of the same configuration.

These measurements were not used to select new SQL rules, candidate weights, or thresholds. Verifying release file hashes does not require another test run: use `scripts/check_release.py`. The training-only checks of the packaged release are recorded in `packaging-audit.json`.

## What was verified after packaging

Import dependency analysis retained 86 code and asset files reachable from the earlier v25 snapshot, with their original bytes intact, and removed five unused experimental modules. An explicit v25 entry point, fixed configuration, and portable launcher were added. The formal 141.21-second measurement used the same implementation before packaging. Relocation and pruning were checked against training behavior; these checks are not presented as a new full test timing run.

The packaging audit confirms identical actions and final SQL for 480 training tasks when replaying saved training feedback, plus identical fresh official-tool rollouts on two training tasks. Documentation translations and ordering changes leave runtime code and weights unchanged.

## Artifacts and limitations

Per-task inputs, predicted SQL, tool observations, databases, and grading references are excluded to avoid redistributing course data. Prediction and score SHA-256 values in the summary identify the complete original files retained during development; those hashes cannot be recomputed from the summary alone. The older launcher and plan hashes in `original-audit.json` also refer to the development workspace, not this package's `scripts/run.py`. The root `SHA256SUMS.json` records the files in this release.

The Joint foundation was developed by the repository's author on another computer. This runtime release does not contain the complete development and training archive from that computer. The added hard-negative selector was fitted on the official training split; subsequent runtime optimization did not retrain it. The reported result is an evaluation on the course's public benchmark, not a hidden-test generalization estimate. Component-level attribution is documented separately in the repository's third-party notices.
