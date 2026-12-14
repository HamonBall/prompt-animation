"""Bound the native Stage 11 matrix and collect failures across isolated processes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.artifact_store import atomic_json, producer_lease
from tools.storage_policy import ARTIFACTS, MiB, enforce, inventory, temporary_bytes

STAGE = ARTIFACTS / 'stages/11'
OUT = STAGE / 'native-final'
PYTHON = Path(sys.executable)
BLENDER = PYTHON.parents[3] / 'blender.exe'
CASES = ('prompt', 'step', 'phase', 'travel', 'knee', 'elbow', 'air', 'seat')


def call(argv, timeout):
    started = time.monotonic()
    try:
        value = subprocess.run(argv, cwd=ROOT, timeout=timeout, capture_output=True,
                               text=True, encoding='utf-8', errors='replace', check=False)
    except subprocess.TimeoutExpired:
        return {'passed': False, 'seconds': round(time.monotonic() - started, 3), 'error': 'deadline exceeded'}
    return {'passed': value.returncode == 0, 'exit': value.returncode,
            'seconds': round(time.monotonic() - started, 3), 'output': (value.stdout + value.stderr)[-1800:]}


def numeric():
    os.environ['PYTHONPATH'] = os.pathsep.join(str(ROOT / name) for name in ('src', 'tests', '.'))
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    tests = ['test_recipe_edits', 'test_recipe_planner', 'test_recipe_composition',
             'test_motion_compiler', 'test_stage10_regression']
    argv = [str(BLENDER), '-b', '-t', '2', '--factory-startup', '--python-exit-code', '1',
            '--python', 'tests/blender_recipe_edits.py', '--']
    with producer_lease(OUT):
        unit = call([str(PYTHON), '-B', '-m', 'unittest', *tests], 90)
        rows = {}
        for case in CASES:
            for rig in ('demo', 'mixamo'):
                arguments = [rig] if case == 'prompt' else ['compound', case, rig]
                rows[f'{case}/{rig}'] = call([*argv, 'save-cases', *arguments], 300 if case == 'prompt' else 150)
                atomic_json(OUT / 'numeric.json', {'unit': unit, 'cases': rows})


def recover_timeouts():
    # Wait for the matrix to release its output lease before writing the merged
    # report. The initial result remains available alongside the retry.
    parent = ARTIFACTS / 'maintenance/jobs/stage11-native-final/report.json'
    deadline = time.monotonic() + 3500
    while time.monotonic() < deadline:
        if parent.is_file():
            state = json.loads(parent.read_text(encoding='utf-8'))['status']
            if state == 'completed':
                return
            if state == 'failed':
                break
            if state in {'cancelled', 'interrupted', 'needs_review'}:
                raise RuntimeError(f'Native matrix ended in state {state}')
        time.sleep(20)
    else:
        raise TimeoutError('Native matrix did not finish in the recovery window')

    path = OUT / 'numeric.json'
    result = json.loads(path.read_text(encoding='utf-8'))
    if len(result['cases']) != len(CASES) * 2:
        raise RuntimeError('Native matrix did not run every assigned case')
    os.environ['PYTHONPATH'] = os.pathsep.join(str(ROOT / name) for name in ('src', 'tests', '.'))
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    argv = [str(BLENDER), '-b', '-t', '2', '--factory-startup', '--python-exit-code', '1',
            '--python', 'tests/blender_recipe_edits.py', '--', 'save-cases']
    with producer_lease(OUT):
        for key, previous in result['cases'].items():
            if previous.get('error') != 'deadline exceeded' or 'previous' in previous:
                continue
            case, rig = key.split('/')
            arguments = [rig] if case == 'prompt' else ['compound', case, rig]
            retry = call([*argv, *arguments], 750 if case == 'prompt' else 420)
            result['cases'][key] = {**retry, 'previous': previous}
            atomic_json(path, result)


def main(operation):
    if operation == 'preflight':
        print(enforce(OUT, growth=40 * MiB, temporary=24 * MiB))
    elif operation == 'numeric':
        numeric()
    elif operation == 'recover':
        recover_timeouts()
    elif operation == 'verify':
        from tools.artifact_bundle import validate_manifest
        from tools.artifact_store import input_identity

        result = json.loads((OUT / 'numeric.json').read_text(encoding='utf-8'))
        assert len(result['cases']) == len(CASES) * 2
        failed = [key for key, row in result['cases'].items() if not row['passed']]
        for key in result['cases'].keys() - set(failed):
            case, rig = key.split('/')
            path = STAGE / 'native-preview' / rig / case
            manifest, _, _ = validate_manifest(path)
            assert manifest['inputs'] == input_identity(path), key
            result_path = path / 'result.json'
            measured = json.loads(result_path.read_text(encoding='utf-8'))
            assert measured['review']['passed'] and len(manifest['expected_frames']) == measured['frames'], key
        print({'native_passed': len(result['cases']) - len(failed), 'native_failed': failed,
               'unit_passed': result['unit']['passed'], 'evidence': str(OUT / 'numeric.json')})
        if failed or not result['unit']['passed']:
            return 1
    elif operation == 'storage':
        values = inventory()
        report = {'budget': enforce(OUT), 'by_class': values['by_class'],
                  'temporary_bytes': temporary_bytes(ARTIFACTS), 'writer_leases': values['leases']}
        atomic_json(OUT / 'storage.json', report)
        print(report['budget'])
    else:
        raise ValueError(f'Unknown Stage 11 evidence operation {operation}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1]))
