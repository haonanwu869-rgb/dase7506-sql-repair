"""Exercise the packaged agent on the first two official TRAIN tasks only."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-dir', type=Path, required=True)
    args = parser.parse_args()
    package = args.package_dir.resolve()
    if not (package / 'mp3_sql/predict.py').is_file():
        parser.error('--package-dir must contain mp3_sql/')
    sys.path[:0] = [str(ROOT / 'agent'), str(package)]
    from mp3_sql.common import load_bank
    from mp3_sql.environment import Tools, rollout
    from entrypoint import create_agent
    rows, manifest, folder = load_bank('train')
    tools = Tools(folder, manifest)
    predictions = [rollout(row, tools, create_agent()) for row in rows[:2]]
    assert len(predictions) == 2
    assert all(p['sql'] and p['tool_calls'] <= 8 for p in predictions)
    print(json.dumps({'passed': True, 'split': 'train', 'tasks': len(predictions),
                      'tool_calls': [p['tool_calls'] for p in predictions]}))


if __name__ == '__main__':
    main()
