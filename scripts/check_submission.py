"""Verify additional course-submission artifacts without rerunning the benchmark."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def main():
    manifest = json.loads((ROOT / "SUBMISSION_MANIFEST.json").read_text(encoding="utf-8"))
    original = json.loads((ROOT / "SHA256SUMS.json").read_text(encoding="utf-8"))
    files = dict(original["files_sha256"])
    files.update(manifest["additional_files_sha256"])
    for name, expected in files.items():
        rel = Path(name)
        assert not rel.is_absolute() and ".." not in rel.parts, name
        assert hashlib.sha256((ROOT / rel).read_bytes()).hexdigest() == expected, name
    size = sum((ROOT / name).stat().st_size for name in files)
    size += (ROOT / "SUBMISSION_MANIFEST.json").stat().st_size
    assert size <= 16 * 1024**2, size
    score = json.loads((ROOT / "outputs/test-score.json").read_text(encoding="utf-8"))
    assert (score["split"], score["n"], score["correct"]) == ("test", 240, 198)
    assert score["predictions_sha256"] == hashlib.sha256((ROOT / "outputs/test.json").read_bytes()).hexdigest()
    print(json.dumps({"passed": True, "files": len(files) + 1, "bytes": size,
                      "test_correct": score["correct"], "test_n": score["n"]}))

if __name__ == "__main__":
    main()
