"""Verify Stage 14 regressions and close the saved media without rebaking."""

import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.artifact_bundle import validate_manifest
from tools.artifact_store import atomic_json, input_identity, producer_lease
from tools import evidence_job
from tools.evidence_job import load_plan
from tools.storage_policy import ARTIFACTS, LIMITS, MiB, confined, enforce, inventory, temporary_bytes
from stage14_media_evidence import MATRIX, OUT, RUNNER, directory, review, storage, verify


REGRESSION_JOB = ARTIFACTS / 'maintenance' / 'jobs' / 'stage14-seat-floor-regression'
REGRESSIONS = {
    'seat': (('chair-standing', '.45'), 'FOUNDATION_STANDING_CHAIR_PASSED'),
    'floor': (('floor-compare',), 'FOUNDATION_FLOOR_COMPARISON'),
}
RIGS = ('demo', 'mixamo')


def verify_regressions():
    report = json.loads((REGRESSION_JOB / 'report.json').read_text(encoding='utf-8'))
    records = {step['id']: step['attempts'][-1] for step in report['steps'] if step['phase'] == 'numeric'}
    for rig in RIGS:
        for case, (_, marker) in REGRESSIONS.items():
            record = records[f'{rig}-{case}']
            assert record['exit_code'] == 0 and not record['reason'], record
            with gzip.open(confined(record['log'], REGRESSION_JOB), 'rt', encoding='utf-8') as stream:
                assert f'{marker} {rig}' in stream.read()
    print('Four existing seat and floor regressions verified.', flush=True)


def measure_saved():
    for case in MATRIX:
        path = directory(case)
        manifest, _, _ = validate_manifest(path)
        result = json.loads((path / 'result.json').read_text(encoding='utf-8'))
        frames = manifest['expected_frames']
        metrics = result['review']['metrics']
        coverage = metrics['prop_collision_coverage']
        assert manifest['schema_version'] == 2 and manifest['inputs'] == input_identity(path)
        assert result['review']['passed'] and metrics['prop_collision_status'] == 'clear'
        assert metrics['prop_support_max_gap_m'] <= .003
        assert coverage['samples'] == len(frames) and coverage['intervals'] == len(frames) - 1
        print(case, len(frames), coverage['intervals'], metrics['prop_support_max_gap_m'], flush=True)


def step(phase, operation):
    return {'id': operation, 'phase': phase,
            'argv': [sys.executable, '-B', str(Path(__file__)), operation], 'timeout_s': 90}


def write(name, steps):
    path = OUT / (name + '.json')
    enforce(OUT, growth=MiB, temporary=0)
    atomic_json(path, {'schema_version': 1, 'steps': steps})
    assert len(load_plan(path)['steps']) == len(steps)
    print(path, flush=True)


def plan_regressions(blender):
    runner = str(ROOT / 'tests' / 'blender_foundation_recipes.py')
    command = [str(Path(blender).resolve(strict=True)), '-b', '-t', '2', '--factory-startup',
               '--python-exit-code', '1', '--python', runner, '--']
    native = [{'id': f'{rig}-{case}', 'phase': 'numeric', 'argv': [*command, rig, *args], 'timeout_s': 250}
              for rig in RIGS for case, (args, _) in REGRESSIONS.items()]
    write('seat-floor-regression', [step('preflight', 'preflight'), *native,
                                  step('verify', 'verify-regressions'), step('storage', 'regression-budget')])


def plan_close():
    write('media-close', [step('preflight', 'preflight'), step('numeric', 'verify-saved-motion'),
                         step('verify', 'verify-media'), step('review', 'review-media'),
                         step('storage', 'storage')])


def plan_media_recovery(blender):
    case = 'mixamo-table'
    assert case in MATRIX
    missing = directory(case)
    assert not any((missing / label).exists() for label in ('front', 'side'))
    verify(('demo-table',))
    for path in (directory('demo-table'), confined(ARTIFACTS / 'maintenance/jobs/stage14-media-matrix')):
        with producer_lease(path):
            pass
    native = {'id': 'render-mixamo-table', 'phase': 'render', 'case_id': case, 'timeout_s': 600,
              'argv': [str(Path(blender).resolve(strict=True)), '-b', '-t', '2', '--factory-startup',
                       '--python-exit-code', '1', '--python', str(RUNNER), '--', 'render', 'mixamo', 'table']}
    write('media-recovery', [step('preflight', 'preflight'), step('numeric', 'verify-saved-motion'), native,
                             step('verify', 'verify-media'), step('review', 'review-media'),
                             step('storage', 'storage')])


def audit_final():
    current = inventory()
    budget = enforce(OUT)
    assert budget['retained_bytes'] == current['bytes'], 'Retained storage changed during the audit'
    assert not current['leases'] and temporary_bytes(ARTIFACTS) == 0
    category_totals = {name: current['by_stage'].get(name, {}).get('bytes', 0)
                       for name in ('assets', 'maintenance', 'exports')}
    for name, size in category_totals.items():
        assert size <= LIMITS[name], (name, size, LIMITS[name])
    case_sizes = {}
    for case in ('demo-chair', *MATRIX):
        path = directory(case)
        _, _, motion = validate_manifest(path)
        size = motion.stat().st_size + (path / 'preview-manifest.json').stat().st_size
        assert size <= LIMITS['case'], (case, size)
        case_sizes[case] = size
    print(json.dumps({'budget': budget, 'by_class': current['by_class'], 'categories': category_totals,
                      'stage14': current['by_stage']['14'], 'case_bytes': case_sizes,
                      'headroom_bytes': LIMITS['global'] - current['bytes'],
                      'temporary_bytes': 0, 'writer_leases': current['leases']}), flush=True)


def regression_budget():
    budget = enforce(OUT)
    assert temporary_bytes(REGRESSION_JOB) == 0
    print(json.dumps({'budget': budget, 'regression_temporary_bytes': 0,
                      'whole_root_temporary_bytes': temporary_bytes(ARTIFACTS)}), flush=True)


def run_bounded_media(plan):
    names = {'media-recovery': 'stage14-media-recovery', 'media-close': 'stage14-media-close'}
    job = names[plan]
    # These plans emit compact verification output and one renderer log.
    # Reserve for those logs within the existing whole-root caps.
    evidence_job.MAX_LOG = 256 * 1024
    evidence_job.MAX_JOB_LOGS = 2 * MiB
    return evidence_job.main(['run', '--plan', str(OUT / (plan + '.json')),
                              '--job', str(ARTIFACTS / 'maintenance/jobs' / job)])


if __name__ == '__main__':
    operation, *args = sys.argv[1:]
    if operation == 'review-media':
        raise SystemExit(review('matrix', MATRIX))
    if operation == 'run-bounded-media':
        raise SystemExit(run_bounded_media(*args))
    actions = {'plan-regressions': plan_regressions, 'plan-close': plan_close,
               'plan-media-recovery': plan_media_recovery,
               'verify-saved-motion': measure_saved, 'verify-media': lambda: verify(MATRIX),
               'verify-regressions': verify_regressions, 'storage': storage,
               'regression-budget': regression_budget,
               'audit-final': audit_final,
               'preflight': lambda: print(enforce(OUT, growth=MiB, temporary=0), flush=True)}
    actions[operation](*args)
