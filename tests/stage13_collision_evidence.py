"""Build and validate the bounded native collision evidence job."""
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import artifact_store as store
from tools.artifact_bundle import validate_manifest
from tools.evidence_job import load_plan
from tools.storage_policy import ARTIFACTS, LIMITS, MiB, confined, enforce, inventory, temporary_bytes


OUT = ARTIFACTS / 'stages' / '13.1'
RUNNER = ROOT / 'tests' / 'blender_object_collision_evidence.py'
PLAN = OUT / 'evidence-plan.json'
REGRESSION_PLAN = OUT / 'regression-plan.json'
REGRESSION_JOB = ARTIFACTS / 'maintenance' / 'jobs' / 'stage13.1-regressions'
INDEX = OUT / 'review-index.json'
RIGS = ('demo', 'mixamo')
VIEWS = ('front', 'side')


def plan_regression(blender):
    blender = Path(blender).resolve(strict=True)
    python = str(Path(sys.executable).resolve(strict=True))
    script = str(ROOT / 'tests' / 'blender_foundation_recipes.py')

    def support(phase, operation):
        return {'id': operation, 'phase': phase, 'argv': [python, '-B', str(Path(__file__)), operation],
                'timeout_s': 90}

    steps = [support('preflight', 'preflight')]
    for rig in RIGS:
        for case, args in (('seat', ['chair-standing', '.45']), ('floor', ['floor-compare'])):
            steps.append({'id': f'{rig}-{case}', 'phase': 'numeric',
                          'argv': [str(blender), '-b', '-t', '2', '--factory-startup', '--python-exit-code', '1',
                                   '--python', script, '--', rig, *args], 'timeout_s': 200})
    steps.extend((support('verify', 'verify-regression'), support('storage', 'storage-regression')))
    enforce(OUT, growth=MiB, temporary=0)
    # This plan is independent of the case writers in OUT/demo and OUT/mixamo.
    store.atomic_json(REGRESSION_PLAN, {'schema_version': 1, 'steps': steps})
    assert len(load_plan(REGRESSION_PLAN)['steps']) == 7
    print(REGRESSION_PLAN, flush=True)


def verify_regression():
    report = json.loads((REGRESSION_JOB / 'report.json').read_text(encoding='utf-8'))
    numeric = {step['id']: step['attempts'][-1] for step in report['steps'] if step['phase'] == 'numeric'}
    assert len(numeric) == 4
    for rig in RIGS:
        for case, marker in (('seat', 'FOUNDATION_STANDING_CHAIR_PASSED'),
                             ('floor', 'FOUNDATION_FLOOR_COMPARISON')):
            result = numeric[f'{rig}-{case}']
            log = confined(result['log'], REGRESSION_JOB)
            assert result['exit_code'] == 0 and not result['reason'] and log.is_file()
            with gzip.open(log, 'rt', encoding='utf-8') as stream:
                assert f'{marker} {rig}' in stream.read()
    print('Four existing seat and floor regressions verified.', flush=True)


def storage_regression():
    print(json.dumps(enforce(OUT)), flush=True)


def plan(blender):
    blender = Path(blender).resolve(strict=True)
    python = Path(sys.executable).resolve(strict=True)

    def support(phase):
        return {'id': phase, 'phase': phase, 'argv': [str(python), '-B', str(Path(__file__)), phase],
                'timeout_s': 90}

    def native(phase, rig, timeout):
        return {'id': f'{phase}-{rig}', 'phase': phase,
                'argv': [str(blender), '-b', '-t', '2', '--factory-startup', '--python-exit-code', '1',
                         '--python', str(RUNNER), '--', phase, rig],
                'timeout_s': timeout, 'case_id': rig}

    enforce(OUT, growth=MiB, temporary=0)
    with store.producer_lease(OUT):
        store.atomic_json(PLAN, {'schema_version': 1, 'steps': [
            support('preflight'), *(native('numeric', rig, 180) for rig in RIGS),
            *(native('render', rig, 360) for rig in RIGS),
            support('verify'), support('review'), support('storage'),
        ]})
    for step in load_plan(PLAN)['steps']:
        if step['phase'] in ('numeric', 'render'):
            assert step['argv'][-2:] == [step['phase'], step['case_id']]
            assert confined(OUT / step['case_id']).parent == OUT
    print(PLAN, flush=True)


def preflight():
    assets = {}
    for rig in RIGS:
        manifest, _, _ = validate_manifest(ARTIFACTS / 'stages' / '11' / 'native-preview' / rig / 'elbow')
        assets[rig] = manifest['asset']['sha256']
    available = enforce(OUT, growth=12 * MiB, temporary=8 * MiB)
    print(json.dumps({'source_assets': assets, 'reservation': available}), flush=True)


def verify():
    results = {}
    for rig in RIGS:
        directory = OUT / rig
        manifest, _, motion = validate_manifest(directory)
        assert store.render_complete(directory, VIEWS)
        result = json.loads((directory / 'result.json').read_text(encoding='utf-8'))
        assert result['status'] == 'collision'
        assert result['source_asset_sha256'] == manifest['asset']['sha256']
        assert result['harness_sha256'] == store.digest(RUNNER)
        assert manifest['expected_frames'] == result['frames'] == list(range(1, 18))
        assert result['full']['coverage']['samples'] == 17 and not result['full']['resource_limited']
        for label in VIEWS:
            view = manifest['views'][label]
            assert [store.digest(directory / label / f'{frame:04d}.png') for frame in result['frames']] == view['frame_hashes']
            assert store.digest(directory / f'{label}-sheet.png') == view['sheet_sha256']
        results[rig] = {'motion_sha256': store.digest(motion), 'frames': result['frames'],
                        'sheets': {label: manifest['views'][label]['sheet_sha256'] for label in VIEWS}}
    return results


def review():
    results = verify()
    waiting = False
    for rig, identity in results.items():
        inspection = OUT / rig / 'inspection.json'
        if not inspection.exists():
            waiting = True
            continue
        record = json.loads(inspection.read_text(encoding='utf-8'))
        assert record['identity'] == identity and set(record['observations']) == set(VIEWS)
        assert all(record['observations'].values())
    with store.producer_lease(OUT):
        store.atomic_json(INDEX, results)
    print('EVIDENCE_RESULT ' + json.dumps({'review_index': str(INDEX)}), flush=True)
    return 75 if waiting else 0


def storage():
    budget = enforce(OUT)
    current = inventory()
    assert temporary_bytes(ARTIFACTS) == 0
    for category in ('assets', 'maintenance', 'exports'):
        assert current['by_stage'].get(category, {}).get('bytes', 0) <= LIMITS[category]
    with store.producer_lease(OUT):
        store.atomic_json(OUT / 'storage.json', {'budget': budget, 'by_class': current['by_class'],
                                                'by_stage': current['by_stage'].get('13.1', {})})
    print(json.dumps(budget), flush=True)


if __name__ == '__main__':
    executable = {'plan': plan, 'preflight': preflight, 'verify': verify, 'review': review, 'storage': storage,
                  'plan-regression': plan_regression, 'verify-regression': verify_regression,
                  'storage-regression': storage_regression}
    result = executable[sys.argv[1]](*sys.argv[2:])
    raise SystemExit(result if type(result) is int else 0)
