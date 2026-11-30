# DASE7506 MP3 submission: Joint v25

**Test: 198/240 (82.50%). Validation: 104/120 (86.67%).**

Student ID: **3036843288**. The frozen CPU-only configuration uses no live model and no LoRA adapter. The test prediction-plus-scoring measurement is 141.21 seconds on Windows; full Linux resource-limit verification is outstanding.

- Read [REPORT.pdf](REPORT.pdf) or [REPORT.md](REPORT.md) for the required methods, controlled ablations, training records, failures, costs, safety discussion, provenance, and exact reproduction commands.
- Upload the complete [outputs/test-score.json](outputs/test-score.json) to the course form. The corresponding complete predictions and traces are [outputs/test.json](outputs/test.json).
- Use an archive URL pinned to this submission's complete Git commit SHA. Do not use a mutable branch ZIP URL.
- Leave the adapter link empty: the earlier LoRA experiments are disclosed in the report but are not part of this submitted runtime.
- Run `python scripts/check_release.py` and `python scripts/check_submission.py` to verify the fixed runtime and added submission materials.

This submission branch preserves every file from source commit `29ad5403bb77d71b05e757226b604a45cb134c32`. It adds the required report, original outputs, and training/evaluation records. The main release README describes the source-only release; this submission adds per-task evidence as required by the course.

The original source manifest is unchanged. `SUBMISSION_MANIFEST.json` covers the added materials except itself and records the source commit. It is an integrity record, not proof of semantic correctness or instructor verification.
