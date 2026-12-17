"""Prepare and preflight isolated Stage 14 native validation."""

import ast
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.artifact_store import atomic_json
from tools.evidence_job import load_plan
from tools.storage_policy import ARTIFACTS, MiB, confined, enforce


OUT = ARTIFACTS / 'stages' / '14'
RUNNER = ROOT / 'tests' / 'blender_object_interaction.py'
PLAN = OUT / 'chair-pilots.json'
JOB = ARTIFACTS / 'maintenance' / 'jobs' / 'stage14-chair-pilots'
UI_PLAN = OUT / 'chair-ui.json'
UI_JOB = ARTIFACTS / 'maintenance' / 'jobs' / 'stage14-chair-ui'
SUPPORT_PLAN = OUT / 'supported-motion.json'
SUPPORT_JOB = ARTIFACTS / 'maintenance' / 'jobs' / 'stage14-supported-motion'
GESTURE_PLAN = OUT / 'mixamo-gesture.json'
GESTURE_JOB = ARTIFACTS / 'maintenance' / 'jobs' / 'stage14-mixamo-gesture'
TABLE_PLAN = OUT / 'table-pilots.json'
TABLE_JOB = ARTIFACTS / 'maintenance' / 'jobs' / 'stage14-table-pilots'
CASES = (
    ('demo', 'stale'),
    ('demo', 'cancel'),
    ('demo', 'fail-solver'),
    ('demo', 'unreachable'),
    ('demo', 'obstructed'),
    ('mixamo', 'chair'),
    ('default', 'chair'),
)
SUPPORT_CASES = (('demo', 'gesture'), ('mixamo', 'table'), ('mixamo', 'gesture'))
GESTURE_CASES = (('mixamo', 'gesture'),)
TABLE_CASES = (('mixamo', 'table'), ('demo', 'table'))
MARKERS = {
    'stale': 'OBJECT_STALE_REVISION_PASSED',
    'cancel': 'OBJECT_CANCELLATION_PASSED',
    'fail-solver': 'OBJECT_SOLVER_ROLLBACK_PASSED',
    'unreachable': 'OBJECT_TABLE_UNREACHABLE_REJECTED',
    'obstructed': 'OBJECT_CHAIR_BACK_REJECTED',
    'chair': 'OBJECT_CHAIR_PASSED',
    'gesture': 'OBJECT_SEATED_GESTURE_PASSED',
    'table': 'OBJECT_TABLE_PASSED',
}


def verify(job=JOB, cases=CASES):
    report = json.loads((job / 'report.json').read_text(encoding='utf-8'))
    records = {step['id']: step['attempts'][-1] for step in report['steps'] if step['phase'] == 'numeric'}
    for rig, case in cases:
        result = records[f'{rig}-{case}']
        assert result['exit_code'] == 0 and not result['reason'], result
        log = confined(result['log'], job)
        with gzip.open(log, 'rt', encoding='utf-8') as stream:
            assert MARKERS[case] in stream.read(), log
    print(f'Verified {len(cases)} Stage 14 native cases.', flush=True)


def verify_ui():
    report = json.loads((UI_JOB / 'report.json').read_text(encoding='utf-8'))
    record, = (step['attempts'][-1] for step in report['steps'] if step['id'] == 'chair-ui')
    assert record['exit_code'] == 0 and not record['reason'], record
    with gzip.open(confined(record['log'], UI_JOB), 'rt', encoding='utf-8') as stream:
        log = stream.read()
    if 'OBJECT_CHAIR_UI_PASSED' not in log:
        raise AssertionError(log[-8000:])
    print('Verified foreground chair recovery, playback, cancellation and reuse.', flush=True)


def plan_ui(blender):
    executable = str(Path(blender).resolve(strict=True))
    budget = [sys.executable, '-B', '-c',
              "from tools.storage_policy import ARTIFACTS, MiB, enforce; "
              "print(enforce(ARTIFACTS / 'stages' / '14', growth=MiB, temporary=0))"]
    steps = [
        {'id': 'space-before', 'phase': 'preflight', 'argv': budget, 'timeout_s': 90},
        {'id': 'chair-ui', 'phase': 'numeric',
         'argv': [executable, '-t', '2', '--factory-startup', '--python-exit-code', '1',
                  '--python', str(ROOT / 'tests' / 'blender_stage14_ui.py')], 'timeout_s': 1650},
        {'id': 'verify', 'phase': 'verify',
         'argv': [sys.executable, '-B', str(Path(__file__)), 'verify-ui'], 'timeout_s': 90},
        {'id': 'space-after', 'phase': 'storage', 'argv': budget, 'timeout_s': 90},
    ]
    enforce(OUT, growth=MiB, temporary=0)
    atomic_json(UI_PLAN, {'schema_version': 1, 'steps': steps})
    assert len(load_plan(UI_PLAN)['steps']) == len(steps)
    print(UI_PLAN, flush=True)


def plan(blender, output=PLAN, cases=CASES, verify_operation='verify'):
    executable = str(Path(blender).resolve(strict=True))
    tree = ast.parse(RUNNER.read_text(encoding='utf-8'), filename=str(RUNNER))
    assignment, = (node.value for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'CASES' for target in node.targets))
    dispatch = {ast.literal_eval(key) for key in assignment.keys}
    assert all(case in dispatch for _, case in cases)
    budget = [sys.executable, '-B', '-c',
              "from tools.storage_policy import ARTIFACTS, MiB, enforce; "
              "print(enforce(ARTIFACTS / 'stages' / '14', growth=MiB, temporary=0))"]
    steps = [{'id': 'space-before', 'phase': 'preflight', 'argv': budget, 'timeout_s': 90}]
    for rig, case in cases:
        steps.append({'id': f'{rig}-{case}', 'phase': 'numeric',
                      'argv': [executable, '-b', '-t', '2', '--factory-startup', '--python-exit-code', '1',
                               '--python', str(RUNNER), '--', rig, case], 'timeout_s': 600})
    steps.extend((
        {'id': 'verify', 'phase': 'verify',
         'argv': [sys.executable, '-B', str(Path(__file__)), verify_operation], 'timeout_s': 90},
        {'id': 'space-after', 'phase': 'storage', 'argv': budget, 'timeout_s': 90},
    ))
    enforce(OUT, growth=MiB, temporary=0)
    atomic_json(output, {'schema_version': 1, 'steps': steps})
    assert len(load_plan(output)['steps']) == len(cases) + 3
    print(output, flush=True)


if __name__ == '__main__':
    if sys.argv[1] == 'verify':
        verify()
    elif sys.argv[1] == 'verify-ui':
        verify_ui()
    elif sys.argv[1] == 'verify-support':
        verify(SUPPORT_JOB, SUPPORT_CASES)
    elif sys.argv[1] == 'verify-gesture':
        verify(GESTURE_JOB, GESTURE_CASES)
    elif sys.argv[1] == 'verify-table':
        verify(TABLE_JOB, TABLE_CASES)
    elif sys.argv[1] == 'plan-ui':
        plan_ui(sys.argv[2])
    elif sys.argv[1] == 'plan-support':
        plan(sys.argv[2], SUPPORT_PLAN, SUPPORT_CASES, 'verify-support')
    elif sys.argv[1] == 'plan-gesture':
        plan(sys.argv[2], GESTURE_PLAN, GESTURE_CASES, 'verify-gesture')
    elif sys.argv[1] == 'plan-table':
        plan(sys.argv[2], TABLE_PLAN, TABLE_CASES, 'verify-table')
    else:
        plan(sys.argv[1])
