"""Native smoke for editing the committed wave through the prompt operator."""

from dataclasses import replace
import json
from pathlib import Path
import sys
from threading import Event, Thread
import time
import traceback
from unittest.mock import Mock, patch

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests'), str(ROOT)]
from avatar_app import main as app
from avatar_app.blender.requests import (bake_request, prepare_preview_request, recipe_playback,
                                         request_frames)
from avatar_app.movement_library import contracts as c


def prompt(text):
    bpy.context.scene.avatar_prompt = text
    result = bpy.ops.avatar.prompt()
    assert result == {'FINISHED'}, bpy.context.scene.avatar_status


def save_case(key, rig, handle, segments, result, provenance):
    from tools.artifact_bundle import validate_manifest
    from tools.artifact_store import (atomic_json, input_identity, producer_lease, save_scene,
                                      write_manifest, write_source_identity)
    from tools.storage_policy import ARTIFACTS, MiB, enforce

    out = ARTIFACTS / 'stages/11' / key
    stored = {key: value for key, value in result.items() if key not in ('measurements', 'recipe_segments')}
    if (out / 'inspection.json').is_file():
        # A concurrent review may already have accepted this exact case. Keep
        # its bundle, media and inspection together when a fresh bake matches.
        manifest, _, _ = validate_manifest(out)
        previous = json.loads((out / 'result.json').read_text(encoding='utf-8'))
        stable = lambda rows: json.dumps({key: value for key, value in rows.items()
                                          if key not in ('action', 'action_uid')}, sort_keys=True)
        assert manifest['complete'] and manifest['inputs'] == input_identity(out)
        assert stable(stored) == stable(previous), 'Fresh replay differs from the reviewed motion'
        assert json.loads((out / 'operation.json').read_text(encoding='utf-8')) == provenance
        return
    enforce(out, growth=5 * MiB, temporary=24 * MiB)
    first = segments[0]
    with producer_lease(out):
        for name, value in (('profile', first.profile), ('entry', first.motion.entry_snapshot),
                            ('executable', first.motion)):
            atomic_json(out / (name + '.json'), c.to_dict(value), compact=True)
        atomic_json(out / 'operation.json', provenance, compact=True)
        atomic_json(out / 'result.json', stored, compact=True)
        write_source_identity(out, rig)
        bpy.context.window.scene = handle.scene
        handle.scene.frame_set(1)
        save_scene(out / 'preview.blend')
        write_manifest(out, handle.scene)
        manifest, _, _ = validate_manifest(out)
        assert manifest['inputs'] == input_identity(out)
        assert len(manifest['expected_frames']) == result['frames']


def main():
    rig = 'mixamo' if 'mixamo' in sys.argv else 'demo'
    avatar = ROOT / ('Hip Hop Mixamo.fbx' if rig == 'mixamo' else 'absent.fbx')
    with patch.object(app, '_default_avatar', return_value=avatar):
        app.main()
    prompt('Wave once with your left hand')
    base = app._state['recipe_playback']
    assert base is not None
    bpy.context.scene.frame_set(38)
    proposal = {'schema_version': 1, 'operation': 'edit', 'changes': [
        {'id': base.segments[0].resolved.recipe.instances[0].instance_id, 'parameters': {'side': 'right'}}]}
    engine = Mock()
    engine.complete.return_value = json.dumps(proposal)
    with patch('avatar_app.planning.action_interpreter.get_model', return_value=engine):
        prompt('Change only the wave to the right hand')
    revised = app._state['recipe_playback']
    assert revised is not base and revised.action != base.action
    assert revised.segments[0].revision == base.segments[0].revision + 1
    assert dict((p.name, p.value) for p in revised.segments[0].resolved.recipe.instances[0].parameters)['side'] == 'right'
    assert len(base.measurements) == len(revised.measurements)
    handle, current = app._state['avatar'], app._state['plan']
    scene = bpy.context.scene
    action = handle.rig.animation_data.action
    scene.frame_set(45)
    patch_base = revised.segments[0].resolved.recipe
    stale = c.RecipePatch(patch_base.recipe_id, patch_base.base_revision - 1,
                         (c.InstancePatch(patch_base.instances[0].instance_id,
                                          (c.ParameterValue('side', 'left'),)),), ())
    try:
        prepare_preview_request(handle, stale, current, revised)
    except c.MotionContractError as exc:
        assert exc.code == 'STALE_REVISION'
    else:
        raise AssertionError('The prompt adapter accepted a stale patch')
    assert handle.rig.animation_data.action == action and scene.frame_current == 45
    valid = replace(stale, base_revision=patch_base.base_revision)
    prepared, revision = prepare_preview_request(handle, valid, current, revised)
    baker = request_frames(handle, prepared, revision=revision)
    next(baker)
    baker.close()
    assert handle.rig.animation_data.action == action and scene.frame_current == 45
    assert app._state['recipe_playback'] is revised
    prompt('Make the whole motion slower')
    slower = app._state['recipe_playback']
    assert slower.segments[0].time_scale == 2
    assert len(slower.measurements) == (len(revised.measurements) - 1) * 2 + 1
    print('STAGE11_WHOLE_SLOWDOWN_PASSED', slower.comparison, flush=True)
    engine.complete.return_value = json.dumps({
        'schema_version': 1, 'operation': 'append', 'selections': [
            {'movement': 'head.nod', 'parameters': {}, 'clauses': ['c1']}], 'omissions': []})
    commit_result = app.commit_result
    append_result = []

    def retain_append(*args):
        commit_result(*args)
        append_result.append(args[2])

    with (patch('avatar_app.planning.action_interpreter.get_model', return_value=engine),
          patch.object(app, 'commit_result', side_effect=retain_append)):
        prompt('Append a nod')
    appended = app._state['recipe_playback']
    assert len(appended.segments) == 2 and appended.segments[0] is slower.segments[0]
    assert len(appended.measurements) > len(slower.measurements)
    if 'save-cases' in sys.argv:
        save_case(f'native-preview/{rig}/prompt', rig, handle, appended.segments, append_result[0], {
            'requests': ['Change only the wave to the right hand', 'Make the whole motion slower', 'Append a nod'],
            'base': c.to_dict(base.segments[0].resolved.recipe),
            'segments': [{'recipe': c.to_dict(segment.resolved.recipe), 'time_scale': segment.time_scale}
                         for segment in appended.segments],
            'side_comparison': revised.comparison, 'timing_comparison': slower.comparison})
    print('STAGE11_EDIT_SMOKE_PASSED', len(revised.measurements), len(appended.measurements),
          revised.comparison, appended.comparison, flush=True)


def live_foreground(case='live-edit'):
    from tools.artifact_bundle import validate_manifest
    from tools.artifact_store import (atomic_json, hold_producer_lease, save_scene,
                                      write_manifest, write_source_identity)
    from tools.storage_policy import enforce
    from avatar_app.models import PlanError
    from avatar_app.planning.local_model import get_model

    assert not bpy.app.background
    out = ROOT / 'artifacts/stages/11' / case
    enforce(out, growth=24 * 1024**2, temporary=32 * 1024**2)
    hold_producer_lease(out)
    avatar = ROOT / 'Hip Hop Mixamo.fbx'
    with patch.object(app, '_default_avatar', return_value=avatar):
        app.main()
    scene, window = bpy.context.scene, bpy.context.window
    area = next(item for item in window.screen.areas if item.type == 'VIEW_3D')
    region = next(item for item in area.regions if item.type == 'WINDOW')
    started = time.monotonic()
    state = {'phase': 'base'}
    request = 'Change only the wave to the right hand. Keep the tempo and the rest of the motion.'
    ready = Event()
    startup_errors = []
    commit_result = app.commit_result

    def retain_result(context, candidate, result, explanation, started, prepared=None):
        commit_result(context, candidate, result, explanation, started, prepared)
        if result.get('comparison') is not None:
            state['result'] = {key: value for key, value in result.items()
                               if key not in ('measurements', 'recipe_segments')}

    capture = patch.object(app, 'commit_result', side_effect=retain_result)
    capture.start()

    def warm_model():
        model = get_model()
        try:
            try:
                model.start()
            except PlanError as exc:
                if 'still loading' not in str(exc):
                    raise
                model.start()
        except Exception as exc:
            startup_errors.append(str(exc))
        finally:
            ready.set()

    Thread(target=warm_model, daemon=True).start()

    def finish(report):
        capture.stop()
        atomic_json(out / 'foreground.json', {**report, 'request': request,
                    'seconds': time.monotonic() - started, 'blender': bpy.app.version_string})
        bpy.ops.wm.quit_blender()

    def tick():
        try:
            if time.monotonic() - started > 270:
                raise TimeoutError('Stage 11 foreground validation timed out')
            with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
                if not ready.is_set():
                    return .1
                if startup_errors:
                    raise RuntimeError(startup_errors[0])
                if app._state['busy']:
                    return .1
                assert not app._state['last_error'], scene.avatar_status
                phase = state['phase']
                if phase == 'base':
                    scene.avatar_prompt = 'Wave once with your left hand'
                    assert bpy.ops.avatar.prompt() == {'RUNNING_MODAL'}
                    state['phase'] = 'correction'
                elif phase == 'correction':
                    state['base'] = app._state['recipe_playback']
                    assert state['base'] is not None
                    scene.frame_set(38)
                    scene.avatar_prompt = request
                    assert bpy.ops.avatar.prompt() == {'RUNNING_MODAL'}
                    state['phase'] = 'measure'
                else:
                    base, revised = state['base'], app._state['recipe_playback']
                    old, new = (clip.segments[0].resolved.recipe for clip in (base, revised))
                    assert revised.previous_revision == old.base_revision
                    assert new.base_revision == old.base_revision + 1 and revised.action_uid != base.action_uid
                    old_params, new_params = ({p.name: p.value for p in recipe.instances[0].parameters}
                                              for recipe in (old, new))
                    assert old_params['side'] == 'left' and new_params == {**old_params, 'side': 'right'}
                    assert len(base.measurements) == len(revised.measurements)
                    edited = revised.segments[0]
                    for name, value in (('recipe', new), ('profile', edited.profile),
                                        ('entry', edited.motion.entry_snapshot)):
                        atomic_json(out / (name + '.json'), c.to_dict(value))
                    atomic_json(out / 'result.json', state['result'], compact=True)
                    write_source_identity(out, 'mixamo')
                    scene.frame_set(1)
                    save_scene(out / 'preview.blend')
                    write_manifest(out, scene)
                    manifest, _, _ = validate_manifest(out)
                    assert len(manifest['expected_frames']) == len(revised.measurements)
                    finish({'passed': True, 'base_recipe': c.to_dict(old), 'revised_recipe': c.to_dict(new),
                            'comparison': revised.comparison, 'frames': len(revised.measurements),
                            'source_map': [c.to_dict(row) for row in revised.segments[0].motion.source_map]})
                    return None
            return .1
        except Exception:
            finish({'passed': False, 'error': traceback.format_exc()})
            return None

    bpy.app.timers.register(tick, first_interval=.1)


def compound(route, rig):
    from avatar_app.movement_library.compiler import compile_recipe
    from avatar_app.movement_library.composer import compose_recipe
    from avatar_app.movement_library.joints import catalog_for_profile
    from avatar_app.planning.action_interpreter import PlannedRecipe
    from blender_movement_coordinated_body_moves import setup, setup_floor_sit
    from test_recipe_composition import instance, recipe

    if route == 'seat':
        handle, profile, entry = setup_floor_sit(rig, 'crouched' if rig == 'mixamo' else 'neutral')
    else:
        poses = {'air': 'air-turned', 'travel': 'air-turned', 'knee': 'raised'}
        handle, profile, entry = setup(rig, poses.get(route, 'crouched'))
    if route == 'elbow':
        from tools.preview_movement import capture_entry, load_entry
        load_entry(handle, ROOT / 'tests/fixtures/shoulders_arms/v1/entry-shoulders-bent.json')
        entry = capture_entry(handle, profile)
    surfaces = tuple(handle.surfaces)
    catalog = catalog_for_profile(profile)

    def movement(key, definition, **params):
        return instance(profile, catalog, key, definition, **params)

    relations = ()
    if route == 'seat':
        items = (movement('seat', 'body.floor_transfer', route='standing_to_seated'),
                 movement('gesture', 'arm.raise', side='right', angle=15))
        relations = (c.Relation('seated-gesture', 'after', 'seat', 'gesture', 0),)
        edit_id, key, value = 'gesture', 'angle', 19
    elif route == 'air':
        items = (movement('stroke', 'arm.stroke', side='right', amplitude_m=.04),)
        edit_id, key, value = 'stroke', 'amplitude_m', .045
    elif route == 'phase':
        items = (movement('steps', 'pattern.steps', lead='right', count=2, distance_m=.06, clearance_m=.04),
                 movement('gesture', 'arm.raise', side='right', angle=15, duration_s=1., hold_s=0.))
        edit_id = None
    elif route == 'travel':
        items = (movement('travel', 'root.travel', distance_m=.25),)
        edit_id = None
    elif route == 'elbow':
        items = (movement('elbow', 'elbow.orient', side='left', angle=8),
                 movement('gaze', 'head.look', yaw=12))
        edit_id, key, value = 'elbow', 'angle', 14
    elif route == 'knee':
        items = (movement('knee', 'knee.lift', side='left', angle=40, support='opposite_planted'),
                 movement('gaze', 'head.look', yaw=12))
        edit_id, key, value = 'knee', 'angle', 50
    else:
        items = (movement('step', 'body.step', side='right', distance_m=.06, clearance_m=.04),
                 movement('gesture', 'arm.raise', side='right', angle=15),
                 movement('wrist', 'wrist.flex', side='left', angle=10),
                 movement('gaze', 'head.look', yaw=10))
        edit_id, key, value = 'wrist', 'angle', 18
    resolved = compose_recipe(recipe(profile, entry, items, relations), entry, profile, surfaces, catalog)
    motion = compile_recipe(resolved, entry, profile, surfaces=surfaces, catalog=catalog)
    planned = PlannedRecipe(resolved, motion, profile, 'airborne' if route == 'air' else 'grounded')
    result = bake_request(handle, planned, revision=planned.revision)
    base = recipe_playback(planned, result)
    if route == 'travel':
        end = replace(base.measurements[-1], revision=planned.revision + 1)
        assert end.root_transform.position != entry.root_transform.position
        next_recipe = replace(recipe(profile, end, (movement('nod', 'head.nod'),)),
                              recipe_id='recipe.appending', operation='append')
        next_resolved = compose_recipe(next_recipe, end, profile, surfaces, catalog)
        proposal = PlannedRecipe(next_resolved, compile_recipe(next_resolved, end, profile,
                                 surfaces=surfaces, catalog=catalog), profile, 'airborne')
    elif edit_id is None:
        proposal = c.RecipePatch(resolved.recipe.recipe_id, planned.revision, (), (),
                                 step_window_v1=c.StepWindowV1('gesture', 'steps', 2))
    else:
        proposal = c.RecipePatch(resolved.recipe.recipe_id, planned.revision,
                                 (c.InstancePatch(edit_id, (c.ParameterValue(key, value),)),), ())
    candidate, revision = prepare_preview_request(handle, proposal, planned, base)
    changed = bake_request(handle, candidate, revision=revision)
    if 'save-cases' in sys.argv:
        save_case(f'native-preview/{rig}/{route}', rig, handle, changed['recipe_segments'], changed, {
            'operation': 'append' if route == 'travel' else 'edit', 'base_recipe': c.to_dict(resolved.recipe),
            'request': c.to_dict(proposal.resolved.recipe if route == 'travel' else proposal),
            'result_recipes': [c.to_dict(segment.resolved.recipe) for segment in changed['recipe_segments']]})
    print('STAGE11_COMPOUND_PASSED', route, rig, changed['comparison'], flush=True)


if __name__ == '__main__':
    if 'live' in sys.argv:
        live_foreground('live-edit-final' if 'final' in sys.argv else 'live-edit')
    elif 'compound' in sys.argv:
        compound(*sys.argv[-2:])
    else:
        main()
