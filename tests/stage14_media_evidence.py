"""Manage Stage 14 storage-v2 media and its explicit inspection gate."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import artifact_store as store
from tools.artifact_bundle import validate_manifest
from tools.evidence_job import load_plan
from tools.storage_policy import ARTIFACTS, MiB, confined, enforce, inventory, temporary_bytes


OUT = ARTIFACTS / 'stages' / '14'
RUNNER = ROOT / 'tests' / 'blender_stage14_evidence.py'
VIEWS = ('front', 'side')
PILOT = ('demo-chair',)
MATRIX = ('demo-repositioned', 'mixamo-chair', 'demo-gesture', 'mixamo-gesture', 'demo-table', 'mixamo-table')
VALID_CASES = set(PILOT + MATRIX)


def directory(case_id):
    if case_id not in VALID_CASES:
        raise ValueError(f'Unsupported object-interaction evidence case: {case_id}')
    rig, case = case_id.split('-', 1)
    return confined(OUT / 'motion' / rig / case, OUT)


def verify(cases):
    identities = {}
    for case in cases:
        path = directory(case)
        manifest, _, motion = validate_manifest(path)
        result = json.loads((path / 'result.json').read_text(encoding='utf-8'))
        frames = manifest['expected_frames']
        assert result['harness_sha256'] == store.digest(RUNNER)
        assert result['fixture_sha256'] == store.digest(ROOT / 'tests' / 'blender_object_interaction.py')
        assert result['review']['passed']
        assert frames == [row['frame'] for row in result['samples']]
        assert store.render_complete(path, VIEWS)
        identities[case] = {'motion_sha256': store.digest(motion), 'frames': frames, 'sheets': {}}
        for label in VIEWS:
            view = manifest['views'][label]
            assert [store.digest(path / label / f'{frame:04d}.png') for frame in frames] == view['frame_hashes']
            sheet = path / f'{label}-sheet.png'
            assert store.digest(sheet) == view['sheet_sha256']
            identities[case]['sheets'][label] = {'path': str(sheet.relative_to(OUT)), 'sha256': store.digest(sheet)}
    return identities


def review(name, cases):
    identities = verify(cases)
    missing = []
    for case, identity in identities.items():
        inspection = directory(case) / 'inspection.json'
        if not inspection.exists():
            missing.append(case)
            continue
        record = json.loads(inspection.read_text(encoding='utf-8'))
        assert record['identity'] == identity and set(record['observations']) == set(VIEWS)
        assert all(record['observations'].values())
    index = OUT / f'{name}-review-index.json'
    store.atomic_json(index, identities)
    print('EVIDENCE_RESULT ' + json.dumps({'review_index': str(index)}), flush=True)
    return 75 if missing else 0


def preflight(cases):
    for case in cases:
        path = directory(case)
        if (path / store.MANIFEST).exists():
            validate_manifest(path)
    print(enforce(OUT, growth=max(4, 3 * len(cases)) * MiB, temporary=96 * MiB), flush=True)


def storage():
    current = inventory()
    assert temporary_bytes(ARTIFACTS) == 0
    print(json.dumps({'budget': enforce(OUT), 'by_class': current['by_class'],
                      'retained_bytes': current['bytes'], 'leases': current['leases']}), flush=True)


def plan(blender, name, cases):
    def support(phase):
        return {'id': phase, 'phase': phase, 'argv': [sys.executable, '-B', str(Path(__file__)),
                                                     phase, name, *cases], 'timeout_s': 90}

    def native(phase, case_id):
        directory(case_id)
        rig, case = case_id.split('-', 1)
        operation = 'save' if phase == 'numeric' else 'render'
        return {'id': f'{phase}-{case_id}', 'phase': phase, 'case_id': case_id, 'timeout_s': 600,
                'argv': [str(Path(blender).resolve(strict=True)), '-b', '-t', '2', '--factory-startup',
                         '--python-exit-code', '1', '--python', str(RUNNER), '--', operation, rig, case]}

    steps = [support('preflight'), *(native('numeric', case) for case in cases),
             *(native('render', case) for case in cases), support('verify'), support('review'), support('storage')]
    output = OUT / f'{name}-media.json'
    enforce(OUT, growth=MiB)
    store.atomic_json(output, {'schema_version': 1, 'steps': steps})
    assert len(load_plan(output)['steps']) == len(steps)
    print(output, flush=True)


if __name__ == '__main__':
    operation, *args = sys.argv[1:]
    if operation == 'plan':
        name, blender = args
        plan(blender, name, {'pilot': PILOT, 'matrix': MATRIX}[name])
    else:
        name, *cases = args
        if operation == 'review':
            raise SystemExit(review(name, cases))
        {'preflight': lambda: preflight(cases), 'verify': lambda: verify(cases),
         'storage': storage}[operation]()
