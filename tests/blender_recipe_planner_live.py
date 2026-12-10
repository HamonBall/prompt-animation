"""Live local-model validation against the measured demo avatar."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]

from tools.artifact_store import (
    atomic_json, digest, files_complete, input_identity, producer_lease, save_scene,
    write_manifest, write_source_identity,
)
from tools.artifact_bundle import validate_manifest
from tools.storage_policy import MiB, confined, enforce


OUT = ROOT / 'artifacts/stages/10'
BLENDER = Path('C:/Program Files/Blender Foundation/Blender 5.1/blender.exe')
PYTHON = BLENDER.parent / '5.1/python/bin/python.exe'
PROMPTS = {
    'compound': 'Nod your head, then wave hello twice with your left hand.',
    'compound-fresh': 'Nod your head, then wave hello twice with your left hand.',
    'knee-palm': 'Bend your left knee a little while rotating your right palm upward.',
    'knee-palm-bound': 'Bend your left knee a little while rotating your right palm upward.',
    'wrist-elbow': 'Wrists at chest height, elbows forward.',
    'metaphor': 'Ripple and uncurl like a ribbon caught in a breeze.',
    'flight': 'Fly like the fish swims.',
    'edit': 'Make only the head nod take longer.',
    'held-out-greeting': 'Give a nod of acknowledgment, then greet me with two waves of your left hand.',
    'held-out-standing': 'Keep standing and never lie down.',
}
PENDING = tuple(f'{case}-structured' for case in (
    'compound', 'knee-palm', 'wrist-elbow', 'metaphor', 'flight', 'edit',
    'held-out-greeting', 'held-out-standing',
))
PROMPTS.update({case: PROMPTS[case.removesuffix('-structured')] for case in PENDING})
PILOT = ('compound-structured', 'wrist-elbow-structured')
VISUAL_CASES = ('compound-structured', 'held-out-greeting-structured', 'metaphor-structured',
                'flight-structured', 'held-out-standing-structured')
RENDERER = ROOT / 'tests/blender_recipe_review.py'
REVIEW_WIDTH = 160


def demo_context(prompt, *, bent_elbows=False):
    """Use the neutral pose established by the public avatar load path."""
    from unittest.mock import patch

    from avatar_app import main as app
    from avatar_app.blender.requests import capture_recipe_context

    with patch.object(app, '_default_avatar', return_value=ROOT / 'absent.fbx'):
        app.main()
    handle, current = app._state['avatar'], app._state['plan']
    if bent_elbows:
        from tools.preview_movement import load_entry

        handle.rig.animation_data_clear()
        current = load_entry(handle, ROOT / 'tests/fixtures/elbows_wrists_hands/v1/entry-chest.json')
    return handle, capture_recipe_context(handle, prompt, current)


def save_measured_preview(directory, handle, result, measured):
    from avatar_app.movement_library import contracts as c

    atomic_json(directory / 'recipe.json', c.to_dict(result.resolved.recipe))
    atomic_json(directory / 'profile.json', c.to_dict(result.profile))
    atomic_json(directory / 'entry.json', c.to_dict(result.motion.entry_snapshot))
    write_source_identity(directory, 'demo')
    atomic_json(directory / 'result.json', measured, compact=True)
    bundle = save_scene(directory / 'preview.blend')
    write_manifest(directory, handle.scene)
    manifest, _, _ = validate_manifest(directory)
    assert manifest['inputs'] == input_identity(directory)
    assert len(manifest['expected_frames']) == measured['frames']
    return bundle


def replay_compound():
    """Recheck the recorded live choice with its invalid, redundant fields repaired."""
    from avatar_app.blender.requests import bake_request
    from avatar_app.planning.action_interpreter import interpret_recipe

    directory = OUT / 'compound'
    source = directory / 'planner-trial.json'
    report = json.loads(source.read_text(encoding='utf-8'))
    assert report['request'] == PROMPTS['compound']
    raw = json.loads(report['trace']['attempts'][-1]['output'])
    relation, = raw['relations']
    assert (relation['kind'], relation['source_event']) == ('after', 'end')
    assert all(row['target']['control_id'] in {instance['movement'] for instance in raw['instances']}
               for row in raw['goals'])
    relation['source_event'] = None
    raw['goals'] = []
    for row in raw['instances']:
        row['parameters'].pop('tempo', None)
        if row['movement'] == 'head.nod':
            row['parameters']['return_policy'] = 'return_to_entry'

    class RecordedModel:
        def complete(self, messages, schema):
            assert 'selections' in schema['properties']
            return json.dumps({'schema_version': 1, 'operation': 'new', 'omissions': [],
                'selections': [
                    {'movement': row['movement'], 'clauses': row['clauses'],
                     'parameters': {name: value for name, value in row['parameters'].items()
                                    if name not in {'angle', 'return_policy'}}}
                    for row in raw['instances']
                ]})

    with producer_lease(directory):
        enforce(directory, growth=8 * MiB, temporary=16 * MiB)
        handle, context = demo_context(report['request'])
        result, _ = interpret_recipe(report['request'], context, model=RecordedModel())
        measured = bake_request(handle, result, revision=result.revision)
        scratch = confined(directory / '.scratch', directory)
        scratch.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix='replay-', dir=scratch) as preview:
            bundle = save_measured_preview(confined(Path(preview), scratch), handle, result, measured)
        atomic_json(directory / 'return-to-entry-replay.json', {
            'recorded_trial_sha256': digest(source), 'inference_reused': True, 'frames': measured['frames'],
            'review': measured['review'], 'bundle': bundle,
            'selected_ids': [row['movement'] for row in raw['instances']],
            'repairs': ['Cleared the redundant end landmark on an after relation',
                        'Removed synthetic control goals for parameters already represented in the selection',
                        'Returned the head to its measured entry after the nod',
                        'Used the registry default tempo because the request specifies no speed'],
        })
    print(f'RECORDED_COMPOUND_BAKE_PASSED {measured["frames"]} frames', flush=True)


def edit_context(context, base='compound-fresh'):
    from dataclasses import replace

    from avatar_app.movement_library import contracts as c
    from avatar_app.movement_library.composer import compose_recipe

    verify_trial(base)
    source = OUT / base / 'recipe.json'
    recipe = c.loads(c.MotionRecipe, source.read_text(encoding='utf-8'))
    resolved = compose_recipe(recipe, context.entry, context.profile, context.surfaces, context.catalog)
    return replace(context, resolved=resolved)


def probe():
    from avatar_app.planning.action_interpreter import interpret_recipe

    class PromptReady(Exception):
        pass

    class ProbeModel:
        def complete(self, messages, schema):
            payload = json.loads(messages[-1]['content'])
            print(json.dumps({
                'case': case, 'input_characters': sum(len(row['content']) for row in messages),
                'choices': [row['id'] for row in payload['choices']],
                'limitations': payload['limitations'],
                'goal_clauses': payload['goal_clauses'],
                'operation': schema['properties']['operation']['enum'][0],
            }), flush=True)
            raise PromptReady

    _, context = demo_context(PROMPTS['compound-fresh'])
    for case in PENDING:
        try:
            # The live edit uses the actual verified compound retry, which is not yet available during preflight.
            if case == 'edit-structured':
                continue
            interpret_recipe(PROMPTS[case], context, model=ProbeModel(), approximate=case in (
                'metaphor-structured', 'flight-structured'))
        except PromptReady:
            continue
        except ValueError as exc:
            if case == 'wrist-elbow-structured' and 'bent elbows' in str(exc):
                print(json.dumps({'case': case, 'expected_neutral_limit': str(exc)}), flush=True)
                continue
            raise
        raise AssertionError(f'No model request captured for {case}')


def spatial_probe():
    from avatar_app.blender.requests import bake_request
    from avatar_app.planning.action_interpreter import interpret_recipe

    prompt = PROMPTS['wrist-elbow-structured']
    handle, context = demo_context(prompt, bent_elbows=True)
    class CheckedTargets:
        def complete(self, messages, schema):
            return json.dumps({
                'schema_version': 1, 'operation': 'new',
                'selections': [{'movement': 'hand.hold', 'parameters': {}, 'clauses': ['c1', 'c2']}],
                'omissions': [],
            })

    planned, _ = interpret_recipe(prompt, context, model=CheckedTargets())
    verified = bake_request(handle, planned, revision=planned.revision)
    assert verified['review']['passed']
    assert len(planned.resolved.recipe.hard_goals) == 4
    print('CHEST_WRIST_AND_ELBOW_GOALS_PASSED', verified['frames'], len(planned.motion.goal_checks), flush=True)


def run_case(case):
    from math import cos, radians

    from avatar_app.blender.requests import bake_request
    from avatar_app.models import PlanError
    from avatar_app.movement_library import contracts as c
    from avatar_app.movement_library.spatial import rotate
    from avatar_app.planning.action_interpreter import PlannedRecipe, interpret_recipe
    from avatar_app.planning.local_model import get_model

    directory = OUT / case
    kind = case.removesuffix('-structured')
    bent_elbows = kind == 'wrist-elbow' and case.endswith('-structured')
    with producer_lease(directory):
        enforce(directory, growth=8 * 1024**2, temporary=16 * 1024**2)
        handle, context = demo_context(PROMPTS[case], bent_elbows=bent_elbows)
        engine = get_model()
        t0 = time.perf_counter()
        report = {'request': PROMPTS[case], 'trace': {},
                  'entry_kind': 'prepared chest-height, bent elbows' if bent_elbows else 'public neutral entry'}
        try:
            if kind == 'edit':
                base = 'compound-structured' if case.endswith('-structured') else 'compound-fresh'
                try:
                    context = edit_context(context, base)
                except (OSError, RuntimeError) as exc:
                    raise PlanError(f'Correction trial needs its verified compound base: {exc}') from exc
                report['base_recipe_sha256'] = digest(OUT / base / 'recipe.json')
            engine.start()
            report['startup_s'] = time.perf_counter() - t0
            result, explanation = interpret_recipe(PROMPTS[case], context, model=engine, trace=report['trace'],
                                                   approximate=kind in ('metaphor', 'flight'))
            report['explanation'] = explanation
            if isinstance(result, PlannedRecipe):
                t0 = time.perf_counter()
                measured = bake_request(handle, result, revision=result.revision)
                report['bake_s'] = time.perf_counter() - t0
                report['measured'] = {'frames': measured['frames'], 'review': measured['review']}
                if case == 'knee-palm-bound':
                    samples = [row['measured'] for row in measured['samples']]
                    overlap = sum(row['left.knee.flexion'] >= 9.
                                  and rotate(row['right.hand.orientation'], (0, 0, 1))[2] >= cos(radians(3))
                                  for row in samples)
                    if not overlap:
                        raise PlanError('Measured left-knee flexion and upward right palm must overlap')
                    report['measured']['simultaneous_knee_and_palm_frames'] = overlap
                report['bundle'] = save_measured_preview(directory, handle, result, measured)
            else:
                report['proposed_edit'] = c.to_dict(result)
            report['status'] = 'passed'
        except PlanError as exc:
            report.update(status='failed', error=str(exc), code=getattr(exc, 'code', None))
            if getattr(exc, 'review', None) is not None:
                report['failed_review'] = exc.review
        finally:
            report.setdefault('startup_s', time.perf_counter() - t0)
            atomic_json(directory / 'planner-trial.json', report)
        print(json.dumps({key: report[key] for key in ('status', 'request', 'startup_s', 'error') if key in report}))
        return int(report['status'] != 'passed')


def check_pending(case):
    if not BLENDER.is_file() or not PYTHON.is_file():
        raise RuntimeError('Blender 5.1 runtime is unavailable')
    if (OUT / case / 'planner-trial.json').exists():
        raise RuntimeError('Review the existing case report before generating another trial')


def preflight(case):
    check_pending(case)
    return enforce(OUT / case, growth=8 * 1024**2, temporary=16 * 1024**2)


def verify_trial(case):
    directory = OUT / case
    report = json.loads((directory / 'planner-trial.json').read_text(encoding='utf-8'))
    if report['status'] != 'passed':
        raise RuntimeError(report['error'])
    if 'measured' not in report:
        if case.removesuffix('-structured') != 'edit' or not report.get('proposed_edit'):
            raise RuntimeError('A successful motion trial needs a measured bundle')
        return None
    manifest, _, motion = validate_manifest(directory)
    if not report['measured']['review']['passed'] or manifest['inputs'] != input_identity(directory):
        raise RuntimeError('Review or source identity changed after the model trial')
    return manifest, motion


def verify_media(case):
    directory = OUT / case
    manifest, motion = verify_trial(case)
    playback = directory / 'playback.json'
    if not manifest['views'] and not any((directory / path).exists() for path in ('front', 'side', 'playback.json')):
        return 10
    recorded = json.loads(playback.read_text(encoding='utf-8'))
    if (recorded['motion_sha256'] != digest(motion) or recorded['result_sha256'] != digest(directory / 'result.json')
            or recorded['renderer_sha256'] != digest(RENDERER) or not manifest['complete']
            or set(manifest['views']) != {'front', 'side'} or not files_complete(directory, manifest)):
        raise RuntimeError('The retained preview failed playback or media identity checks')
    return 0


def media_width(frames):
    if frames > 240:
        return 128
    return 144 if frames > 175 else REVIEW_WIDTH


def media_growth(frames):
    cells = ((frames + 7) // 8) * 8
    return (frames + cells) * media_width(frames)**2 * 8 + MiB


def review_case(case):
    path = OUT / 'review' / case / 'inspection.json'
    if not path.is_file():
        return 75
    inspection = json.loads(path.read_text(encoding='utf-8'))
    manifest, motion = verify_trial(case)
    if (inspection['motion_sha256'] != digest(motion) or set(inspection['views']) != {'front', 'side'}
            or any(not row['observations'].strip() or row['sha256'] != manifest['views'][view]['media']['sha256']
                   for view, row in inspection['views'].items())):
        raise RuntimeError('Review does not identify the current viewed media')
    return 0


def render_plan(group, *, bake_first=False):
    from tools.evidence_pipeline import build

    script = str(Path(__file__))
    def command(operation, case=group):
        return [str(PYTHON), '-B', script, operation, case]

    cases = []
    for case in VISUAL_CASES if group == 'visual' else (group,):
        # The bound limb recipe's probe measured 268 frames; reserve with
        # the same renderer width before the fresh bundle is available.
        width = media_width(268 if bake_first else len(verify_trial(case)[0]['expected_frames']))
        render_argv = [str(BLENDER), '--background', '--factory-startup', '--threads', '2',
                       '--python-exit-code', '1', '--python', str(RENDERER), '--', case, '10', str(width)]
        cases.append({'id': case, 'directory': str(OUT / case), 'check_argv': command('check-media', case),
                      'render_argv': render_argv, 'timeout_s': 900})
    config = OUT / f'{group}-render-config.json'
    atomic_json(config, {
        'schema_version': 1, 'preflight_argv': command('reserve-bound' if bake_first else 'reserve-media'),
        'numeric_gate_argv': command('ensure-bound' if bake_first else 'verify'),
        'verify_argv': command('check-media'),
        'review_check_argv': command('review'), 'storage_argv': command('budget'),
        'review_directory': str(OUT / 'review' / group),
        'cases': cases,
    })
    build(config, OUT / f'{group}-render-plan.json')


def live_argv(case, operation='live'):
    return [str(BLENDER), '--background', '--factory-startup', '--threads', '2',
            '--python-exit-code', '1', '--python', str(Path(__file__)), '--', operation, case]


def batch_plan(group):
    from tools.evidence_job import load_plan

    script = str(Path(__file__))
    def command(operation):
        return [str(PYTHON), '-B', script, operation, group]

    cases = PILOT if group == 'pilot' else tuple(case for case in PENDING if case not in PILOT)
    steps = [{'id': 'reserve', 'phase': 'preflight', 'argv': command('reserve-batch'), 'timeout_s': 90}]
    steps.extend({'id': case, 'phase': 'numeric', 'argv': live_argv(case, 'collect'), 'timeout_s': 3600}
                 for case in cases)
    steps.extend([
        {'id': 'check-every-trial', 'phase': 'verify', 'argv': command('verify-batch'), 'timeout_s': 90},
        {'id': 'budget', 'phase': 'storage', 'argv': command('budget'), 'timeout_s': 30},
    ])
    path = OUT / f'structured-{group}-plan.json'
    atomic_json(path, {'schema_version': 1, 'steps': steps})
    load_plan(path)


def main(operation, case):
    if case == 'visual':
        if operation == 'render-plan':
            render_plan(case)
        elif operation == 'reserve-media':
            pending = [len(verify_trial(name)[0]['expected_frames'])
                       for name in VISUAL_CASES if verify_media(name) == 10]
            upper = max(map(media_growth, pending), default=0)
            # Only one case renders at a time. Include the encoded results of
            # earlier cases in the conservative retained-growth allowance.
            growth = upper + 4 * MiB * max(0, len(pending) - 1)
            print(json.dumps(enforce(OUT, growth=growth, temporary=upper)))
        elif operation == 'verify':
            for name in VISUAL_CASES:
                verify_trial(name)
        elif operation == 'check-media':
            if any(verify_media(name) != 0 for name in VISUAL_CASES):
                raise RuntimeError('The visual batch is missing a verified case')
        elif operation == 'review':
            return 75 if any(review_case(name) == 75 for name in VISUAL_CASES) else 0
        elif operation == 'budget':
            print(json.dumps(enforce(OUT)))
        else:
            raise ValueError(f'Unsupported operation on the visual group: {operation}')
        return 0
    if operation == 'plan':
        preflight(case)
        script = str(Path(__file__))
        native = live_argv(case)
        steps = [
            {'id': name, 'phase': phase, 'argv': argv, 'timeout_s': limit}
            for name, phase, argv, limit in (
                ('reserve', 'preflight', [str(PYTHON), '-B', script, 'preflight', case], 30),
                # The CPU pilot generated 476 tokens in 407 s. Allow two
                # bounded completions plus model startup and a strict bake.
                ('model-and-bake', 'numeric', native, 3600),
                ('check-trial', 'verify', [str(PYTHON), '-B', script, 'verify', case], 30),
                ('budget', 'storage', [str(PYTHON), '-B', script, 'budget', case], 30),
            )
        ]
        atomic_json(OUT / f'{case}-plan.json', {'schema_version': 1, 'steps': steps})
    elif operation == 'preflight':
        print(json.dumps(preflight(case)))
    elif operation == 'live':
        return run_case(case)
    elif operation == 'batch-plan':
        batch_plan(case)
    elif operation == 'probe':
        probe()
    elif operation == 'spatial-probe':
        if case != 'wrist-elbow-structured':
            raise ValueError('Spatial probe uses the prepared wrist and elbow case')
        spatial_probe()
    elif operation == 'reserve-batch':
        cases = PILOT if case == 'pilot' else tuple(name for name in PENDING if name not in PILOT)
        for name in cases:
            check_pending(name)
        print(json.dumps(enforce(OUT, growth=len(cases) * 8 * MiB, temporary=16 * MiB)))
    elif operation == 'collect':
        # Record all classified outcomes before the strict multi-case gate.
        run_case(case)
    elif operation == 'verify-batch':
        failures = {}
        cases = PILOT if case == 'pilot' else tuple(name for name in PENDING if name not in PILOT)
        for name in cases:
            try:
                verify_trial(name)
            except (OSError, ValueError, RuntimeError) as exc:
                failures[name] = str(exc)
        if failures:
            raise RuntimeError(json.dumps(failures))
    elif operation == 'replay':
        if case != 'compound':
            raise ValueError('Recorded replay is defined for the failed compound trial')
        replay_compound()
    elif operation == 'verify':
        verify_trial(case)
    elif operation == 'render-plan':
        verify_trial(case)
        render_plan(case)
    elif operation in ('bound-plan', 'reserve-bound', 'ensure-bound'):
        if case != 'knee-palm-bound':
            raise ValueError('This operation requires the bound knee and palm case')
        exists = (OUT / case / 'planner-trial.json').is_file()
        if operation == 'bound-plan':
            render_plan(case, bake_first=True)
        elif operation == 'reserve-bound':
            frames = len(verify_trial(case)[0]['expected_frames']) if exists else 268
            upper = media_growth(frames)
            print(json.dumps(enforce(OUT / case, growth=upper + (0 if exists else 8 * MiB),
                                     temporary=max(upper, 16 * MiB))))
        else:
            if not exists:
                import subprocess

                subprocess.run(live_argv(case), check=True)
            manifest, _ = verify_trial(case)
            if media_width(len(manifest['expected_frames'])) != media_width(268):
                raise RuntimeError('Fresh limb frame count requires a different render reservation')
    elif operation == 'reserve-media':
        manifest, _ = verify_trial(case)
        upper = media_growth(len(manifest['expected_frames']))
        print(json.dumps(enforce(OUT / case, growth=upper, temporary=upper)))
    elif operation == 'check-media':
        return verify_media(case)
    elif operation == 'review':
        return review_case(case)
    elif operation == 'budget':
        print(json.dumps(enforce(OUT if case in ('batch', 'pilot') else OUT / case)))
    else:
        raise ValueError(f'Unknown planner trial operation {operation}')
    return 0


if __name__ == '__main__':
    args = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else sys.argv[1:]
    batch_operations = ('batch-plan', 'probe', 'reserve-batch', 'verify-batch')
    regression_reviews = ('regression/mirror', 'regression/concurrent')
    review_operations = ('render-plan', 'reserve-media', 'verify', 'check-media', 'review', 'budget')
    if (len(args) != 2 or args[1] not in {*PROMPTS, *regression_reviews, 'batch', 'pilot', 'visual'}
            or args[1] in regression_reviews and args[0] not in review_operations
            or (args[0] in batch_operations) != (args[1] in ('batch', 'pilot') and args[0] != 'budget')):
        raise SystemExit('Specify an operation and a named planner trial')
    status = main(*args)
    if args[0] == 'live' and status:
        raise RuntimeError('Planner trial failed; see recorded model and validation output')
    raise SystemExit(status)
