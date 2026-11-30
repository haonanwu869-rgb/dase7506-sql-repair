"""Run the unchanged official predictor and scorer with fixed v25 settings."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import time

import psutil
from cpu_topology import physical_core_cpus

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package-dir', type=Path, required=True,
                        help='Official archive directory containing mp3_sql/')
    parser.add_argument('--split', choices=['train', 'validation', 'test'], required=True)
    parser.add_argument('--out', type=Path, required=True, help='New output directory')
    args = parser.parse_args()
    package, out = args.package_dir.resolve(), args.out.resolve()
    if not (package / 'mp3_sql/predict.py').is_file():
        parser.error('--package-dir must contain the unchanged official mp3_sql package')
    if out.exists():
        parser.error('--out already exists; select a new directory to preserve previous results')
    if sys.version_info[:2] not in {(3, 11), (3, 12)}:
        parser.error('Use Python 3.11 or 3.12; the published timing used Python 3.12.0')
    source = ROOT / 'agent'
    interpreter = Path(getattr(sys, '_base_executable', sys.executable)
                       if os.name == 'nt' else sys.executable)
    env = dict(os.environ)
    dependencies = list(dict.fromkeys([sysconfig.get_path('purelib'), sysconfig.get_path('platlib')]))
    env.update(PYTHONUTF8='1', PYTHONUNBUFFERED='1', PYTHONDONTWRITEBYTECODE='1',
               PYTHONHASHSEED='0', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1',
               OPENBLAS_NUM_THREADS='1',
               PYTHONPATH=os.pathsep.join([str(source), str(package), *dependencies]))
    for key in ('MP3_ADAPTER_DIR', 'MP3_MODEL_LOG', 'MP3_BASE_MODEL'):
        env.pop(key, None)
    cpus = physical_core_cpus()
    psutil.Process().cpu_affinity(cpus)
    limited = False
    if sys.platform.startswith('linux'):
        import resource
        limits = resource.getrlimit(resource.RLIMIT_AS)
        cap = min([2 * 1024**3] + [n for n in limits if n >= 0])
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        limited = True
    out.mkdir(parents=True)
    predictions = out / f'{args.split}.json'
    commands = [
        [str(interpreter), '-m', 'mp3_sql.predict', '--split', args.split, '--workers', '4',
         '--method', str(source / 'entrypoint.py'), '--checkpoint', str(source / 'v25.json'),
         '--output', str(predictions)],
        [str(interpreter), '-m', 'mp3_sql.score', '--split', args.split, '--workers', '4',
         '--predictions', str(predictions), '--output', str(out / f'{args.split}-score.json')],
    ]
    timings = []
    for command in commands:
        start = time.perf_counter()
        subprocess.run(command, env=env, cwd=ROOT, check=True)
        timings.append(time.perf_counter() - start)
    report = {
        'variant': 'v25-fast', 'split': args.split, 'interpreter': str(interpreter),
        'cpus': cpus, 'workers': 4, 'prediction_seconds': timings[0],
        'scoring_seconds': timings[1], 'total_seconds': sum(timings),
        'within_180_seconds': sum(timings) < 180,
        'linux_address_limit_enforced': limited,
    }
    (out / 'runtime.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
