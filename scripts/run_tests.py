"""Run isolated core and native adapter regressions without real QQ transports."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def _parse_jobs(value):
    try:
        jobs = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError('jobs must be an integer >= 0') from error
    if jobs < 0:
        raise argparse.ArgumentTypeError('jobs must be >= 0')
    return jobs


def _run_suite(name, *, core, extra_paths):
    with tempfile.TemporaryDirectory(prefix=f'dafeiyu-tests-{Path(name).stem}-') as temporary:
        work = Path(temporary)
        (work / 'data/plugins').mkdir(parents=True)
        paths = [ROOT / 'src', work, ROOT / 'plugins']
        if not core:
            paths.append(ROOT / 'framework')
        paths.extend(extra_paths)
        existing = os.environ.get('PYTHONPATH', '')
        py_path = os.pathsep.join(map(str, paths))
        if existing:
            py_path = py_path + os.pathsep + existing
        env = dict(os.environ, ASTRBOT_ROOT=str(work), REFACTOR_STAGE=str(ROOT / 'plugins'),
                   DAFEIYU_CORE_ONLY='1' if core else '',
                   PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONPATH=py_path)
        result = subprocess.run(
            [sys.executable, '-B', str(ROOT / 'tests/run_isolated.py'),
             str(ROOT / 'tests' / name), str(ROOT / 'plugins')],
            cwd=work, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
        output = result.stdout + result.stderr
        matches = re.findall(r'Ran (\d+) tests? in ([^\n]+)', output)
        count = int(matches[-1][0]) if matches else 0
        detail = f'{count} tests, {matches[-1][1]}' if matches else 'no test summary'
        return name, result.returncode, count, detail, output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core', action='store_true', help='Check the core without AstrBot on sys.path')
    parser.add_argument('-j', '--jobs', type=_parse_jobs, default=1,
                        help='Parallel worker count (0 = auto up to 8, default 1)')
    parser.add_argument('--extra-path', action='append', default=[],
                        help='Additional directory appended to child PYTHONPATH')
    parser.add_argument('tests', nargs='*', help='Optional test filenames')
    args = parser.parse_args()
    names = args.tests or (['test_core_architecture.py'] if args.core else
                           sorted(path.name for path in (ROOT / 'tests').glob('test_*.py')))
    for name in names:
        if Path(name).name != name or not (ROOT / 'tests' / name).is_file():
            parser.error(f'Unknown test filename: {name}')
    extra_paths = [Path(p).resolve() for p in args.extra_path]
    workers = min(os.cpu_count() or 1, 8) if args.jobs == 0 else args.jobs
    workers = max(1, min(workers, len(names) or 1))
    failed = []
    total = 0

    def report(name, code, count, detail, output):
        nonlocal total
        total += count
        print(f'[{"PASS" if code == 0 else "FAIL"}] {name}: {detail}', flush=True)
        if code:
            failed.append(name)
            print(output, flush=True)

    if workers == 1:
        for name in names:
            report(*_run_suite(name, core=args.core, extra_paths=extra_paths))
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_run_suite, name, core=args.core, extra_paths=extra_paths): name for name in names}
            for future in as_completed(futures):
                report(*future.result())
    print(f'{total} tests across {len(names)} suites; {len(failed)} failing suites.', flush=True)
    return int(bool(failed))


if __name__ == '__main__':
    raise SystemExit(main())
