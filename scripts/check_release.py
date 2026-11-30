"""Check frozen file hashes, Python syntax, config, and common secret signatures."""
import ast
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def main():
    manifest = json.loads((ROOT / 'SHA256SUMS.json').read_text(encoding='utf-8'))
    forbidden = {'.venv', '.local', 'outputs', 'data', 'datasets', '__pycache__', '.git'}
    signatures = [r'sk-[A-Za-z0-9_-]{20,}', r'gh[pousr]_[A-Za-z0-9]{20,}',
                  r'github_pat_[A-Za-z0-9_]{20,}', r'-----BEGIN [A-Z ]*PRIVATE KEY-----']
    total = 0
    for name, expected in manifest['files_sha256'].items():
        rel = Path(name)
        assert not rel.is_absolute() and '..' not in rel.parts, name
        assert not forbidden.intersection(rel.parts), name
        assert not rel.name.startswith('.env'), name
        data = (ROOT / rel).read_bytes()
        assert hashlib.sha256(data).hexdigest() == expected, name
        text = data.decode('utf-8-sig')
        assert not any(re.search(pattern, text) for pattern in signatures), name
        assert not re.search(r'[A-Za-z]:[\\/](?:Users|Desktop|Downloads)[\\/]', text), name
        if rel.suffix == '.py':
            ast.parse(text, filename=name)
        if rel.suffix == '.json':
            json.loads(text)
        total += len(data)
    config = json.loads((ROOT / 'agent/v25.json').read_text(encoding='utf-8'))
    assert config == {'memory': True, 'review': True, 'policy': 'off'}
    inherited = json.loads((ROOT / 'provenance/runtime-source.json').read_text(encoding='utf-8'))
    for name, expected in inherited['files_sha256'].items():
        assert hashlib.sha256((ROOT / 'agent' / name).read_bytes()).hexdigest() == expected, name
    agent_size = sum((ROOT / name).stat().st_size for name in manifest['files_sha256']
                     if name.startswith('agent/'))
    assert agent_size <= 16 * 1024**2
    print(json.dumps({'passed': True, 'files': len(manifest['files_sha256']),
                      'bytes': total, 'agent_bytes': agent_size,
                      'unchanged_inherited_runtime_files': len(inherited['files_sha256']),
                      'secret_signature_matches': 0}))


if __name__ == '__main__':
    main()
