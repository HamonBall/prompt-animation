"""Run and verify Stage 11 review media from accepted numeric bundles."""

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.artifact_bundle import validate_manifest
from tools.artifact_store import atomic_json, digest, files_complete, input_identity
from tools.evidence_job import load_plan
from tools.storage_policy import ARTIFACTS, LIMITS, MiB, confined, enforce, inventory, temporary_bytes

STAGE = ARTIFACTS / 'stages/11'
RENDERER = ROOT / 'tests/blender_recipe_review.py'
PYTHON = Path(sys.executable)
BLENDER = PYTHON.parents[3] / 'blender.exe'
VIEWS = {'front', 'side'}


def reserve_media(frames):
    # The 142-frame pilot used 749,276 bytes for both views and sheets.
    # Reserve additional space for the imported rig and longer takes.
    return 2 * MiB + frames * 9000


def render_width(frames, headroom):
    # Match the full per-view bounds in render_view and encode_view. Leave
    # room for the first view's media, sheets and temporary PNGs while the
    # second view is rendering. Both views use the same dimensions.
    cells = 8 * math.ceil(frames / 8)
    for width in (144, 128, 112, 96):
        render = (frames + cells) * width**2 * 8 + 65536
        encode = frames * width**2 * 8 + 16 * MiB
        if max(render, encode) + 4 * MiB <= headroom:
            return width
    raise RuntimeError(f'{frames} frames need more storage headroom for 96 px lossless views')


def numeric(key):
    out = confined(STAGE / key, STAGE)
    manifest, _, motion = validate_manifest(out)
    result = json.loads((out / 'result.json').read_text(encoding='utf-8'))
    if not (manifest['inputs'] == input_identity(out) and result['review']['passed']
            and result['frames'] == len(manifest['expected_frames'])):
        raise ValueError(f'Numeric or producer identity changed: {key}')
    return out, manifest, motion


def visual(key):
    out, manifest, motion = numeric(key)
    playback = json.loads((out / 'playback.json').read_text(encoding='utf-8'))
    if not (playback['motion_sha256'] == digest(motion) and playback['renderer_sha256'] == digest(RENDERER)
            and playback['result_sha256'] == digest(out / 'result.json') and manifest['complete']
            and set(manifest['views']) == VIEWS and files_complete(out, manifest)):
        raise ValueError(f'Playback or media integrity failed: {key}')
    return out, manifest, playback


def make_plan(group, keys):
    prerequisite = keys.pop(0).removeprefix('after=') if keys and keys[0].startswith('after=') else None
    groups = {'group': group, 'cases': keys, 'prerequisite': prerequisite}
    config = STAGE / f'{group}-visual-cases.json'
    atomic_json(config, groups)

    def step(id, phase, limit, *args):
        return {'id': id, 'phase': phase, 'timeout_s': limit,
                'argv': [str(PYTHON), '-B', str(Path(__file__)), phase, str(config), *args]}

    steps = [step('reserve', 'preflight', 3700 if prerequisite else 90),
             step('verified-numeric', 'numeric', 180)]
    steps.extend(step(f'render-{i + 1}', 'render', 960, key) for i, key in enumerate(keys))
    steps += [step('verify-all-views', 'verify', 180), step('actual-inspection', 'review', 180),
              step('budget', 'storage', 60)]
    plan = STAGE / f'{group}-visual-plan.json'
    atomic_json(plan, {'schema_version': 1, 'steps': steps})
    load_plan(plan)
    print(plan)


def inspect_case(key, observations):
    out, manifest, playback = visual(key)
    if set(observations) != VIEWS or not all(isinstance(value, str) and value.strip()
                                              for value in observations.values()):
        raise ValueError('Record distinct actual observations for each inspected view')
    atomic_json(out / 'inspection.json', {'motion_sha256': playback['motion_sha256'],
        'frames': manifest['expected_frames'], 'views': {view: {
            'sha256': manifest['views'][view]['media']['sha256'],
            'sheet_sha256': manifest['views'][view]['sheet_sha256'], 'observations': observations[view],
        } for view in sorted(VIEWS)}})


def wait_for_numeric(job):
    directory = confined(ARTIFACTS / 'maintenance/jobs' / job, ARTIFACTS / 'maintenance/jobs')
    report = directory / 'report.json'
    if not (directory / 'plan.json').is_file():
        raise ValueError(f'No managed numeric job with this plan: {job}')
    deadline = time.monotonic() + 3500
    while time.monotonic() < deadline:
        if report.is_file():
            state = json.loads(report.read_text(encoding='utf-8'))['status']
            if state == 'completed':
                return
            if state in {'failed', 'needs_review', 'cancelled', 'interrupted'}:
                raise RuntimeError(f'Numeric prerequisite did not pass: {job} ({state})')
        time.sleep(20)
    raise TimeoutError(f'Numeric prerequisite exceeded its wait budget: {job}')


def main(operation, arg, *extra):
    if operation == 'plan':
        make_plan(arg, list(extra))
        return 0
    if operation == 'inspect':
        inspect_case(arg, json.loads(Path(extra[0]).read_text(encoding='utf-8-sig')))
        return 0
    config = json.loads(Path(arg).read_text(encoding='utf-8'))
    keys = config['cases']
    if operation == 'preflight':
        if config.get('prerequisite'):
            wait_for_numeric(config['prerequisite'])
        pending = [numeric(key) for key in keys if not (STAGE / key / 'playback.json').is_file()]
        frames = sum(len(manifest['expected_frames']) for _, manifest, _ in pending)
        growth = sum(reserve_media(len(manifest['expected_frames'])) for _, manifest, _ in pending)
        budget = enforce(STAGE, growth=growth, temporary=64 * MiB if pending else 0)
        print({**budget, 'headroom_bytes': LIMITS['global'] - budget['retained_bytes'], 'frames': frames})
    elif operation == 'numeric':
        for key in keys:
            numeric(key)
    elif operation == 'render':
        key, = extra
        if (STAGE / key / 'playback.json').is_file():
            visual(key)
        else:
            _, manifest, _ = numeric(key)
            frames = len(manifest['expected_frames'])
            budget = enforce(STAGE, growth=reserve_media(frames), temporary=64 * MiB)
            width = render_width(frames, LIMITS['global'] - budget['retained_bytes'])
            print(f'Rendering {key}: {frames} frames per view at {width} px', flush=True)
            receipt = subprocess.run([str(BLENDER), '-b', '-t', '2', '--factory-startup', '--python-exit-code',
                '1', '--python', str(RENDERER), '--', key, '11', str(width)], cwd=ROOT, check=False)
            if receipt.returncode:
                return receipt.returncode
            visual(key)
    elif operation == 'verify':
        for key in keys:
            visual(key)
    elif operation == 'review':
        pending = []
        for key in keys:
            out, manifest, playback = visual(key)
            inspection = out / 'inspection.json'
            if not inspection.is_file():
                pending.append({'case': key, 'frames': len(manifest['expected_frames']),
                                'front': str(out / 'front-sheet.png'), 'side': str(out / 'side-sheet.png')})
                continue
            data = json.loads(inspection.read_text(encoding='utf-8'))
            if (data['motion_sha256'] != playback['motion_sha256'] or data['frames'] != manifest['expected_frames']
                    or set(data['views']) != VIEWS or any(
                        not item['observations'] or item['sha256'] != manifest['views'][view]['media']['sha256']
                        or item['sheet_sha256'] != digest(out / f'{view}-sheet.png')
                        for view, item in data['views'].items())):
                raise ValueError(f'Inspection identity changed: {key}')
        index = STAGE / f"{config['group']}-review-index.json"
        atomic_json(index, {'pending': pending, 'cases': keys})
        print(json.dumps({'review_index': str(index), 'pending': len(pending)}))
        return 75 if pending else 0
    elif operation == 'storage':
        budget = enforce(STAGE)
        if config['group'] == 'native-reviewed':
            observed = inventory()
            scratch = temporary_bytes(ARTIFACTS)
            supervisor_lock = (ARTIFACTS / 'maintenance/jobs/stage11-visual-native-reviewed'
                               / '.artifact-writer.lock').resolve()
            active = [lease for lease in observed['leases'] if lease.get('active') and not (
                lease.get('pid') == os.getppid() and Path(lease['path']).resolve() == supervisor_lock)]
            if scratch or active:
                raise RuntimeError(f'Final accounting found {scratch} temporary bytes and {len(active)} active writers')
            atomic_json(STAGE / 'final-storage.json', {'budget': budget, 'by_class': observed['by_class'],
                'stage': observed['by_stage'].get('11'), 'temporary_bytes': scratch, 'active_writers': active})
        print(budget)
    return 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))
