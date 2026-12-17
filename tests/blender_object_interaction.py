"""Native Stage 14 request, measured support and transaction cases."""

import json
from dataclasses import replace
from pathlib import Path
import sys
from unittest.mock import patch

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]

from avatar_app import main, scene_contracts as props
from avatar_app.blender.interactions import _chair_placement, interaction_frames, plan_object_request
from avatar_app.blender.objects import build_objects, commit_candidate_objects, scene_snapshot, update_objects
from avatar_app.blender.primitive import FragmentAdapter
from avatar_app.movement_library.contracts import MotionContractError
from avatar_app.models import PlanError


def bake(handle, prompt):
    request = plan_object_request(handle, prompt, bpy.context)
    builder = interaction_frames(handle, request, main._state['plan'], lambda _: None,
                                 cancelled=lambda: False, approximate=False)
    try:
        while True:
            next(builder)
    except StopIteration as completed:
        return completed.value
    except PlanError as error:
        review = getattr(error, 'review', {})
        issues = review.get('issues', ())
        print(json.dumps({'details': getattr(error, 'details', {}), 'metrics': review.get('metrics'),
                          'issue_count': len(issues), 'issues': issues[:4],
                          'first_definite': next((issue for issue in issues if issue.get('classification') == 'definite'),
                                                 None)}, allow_nan=False), flush=True)
        raise


def add(handle, obj):
    commit_candidate_objects(build_objects(handle.scene, (obj,),
                                           base_revision=scene_snapshot(handle.scene).revision,
                                           transaction_id='fixture'))


def check_chair(handle, result):
    review = result['review']
    assert review['passed'] and review['metrics']['prop_collision_status'] == 'clear', review
    assert review['metrics']['prop_collision_coverage']['intervals'] == result['frames'] - 1
    assert all({'left.sole', 'right.sole'} <= set(row['active_support_anchors']) for row in result['samples'])
    assert 'pelvis.support' in result['samples'][-1]['active_support_anchors']
    assert abs(result['samples'][-1]['support_skin_gaps_m']['pelvis.support']) <= .003
    assert result['interaction_object'].object_id == scene_snapshot(handle.scene).objects[0].object_id
    print('OBJECT_CHAIR_PASSED', result['frames'], review['metrics'], flush=True)


def chair(handle):
    result = bake(handle, 'Sit on a chair')
    check_chair(handle, result)
    return result


def fixed_chair(handle, height=.49, shift=.025, depth=.46):
    spec = props.ObjectSpec('obj.fixture-chair', 1, 'chair', (.46, depth, height / .52),
                            props.Placement((0, 0, 0)), 'material.default', True,
                            props.RequestProvenance(('chair',), 'scene_add'))
    placement = _chair_placement(handle, spec)
    position = tuple(a + shift * b for a, b in zip(
        placement.position, (handle.rig.matrix_world.to_3x3() @ handle.right).normalized(), strict=True))
    spec = replace(spec, placement=replace(placement, position=position))
    add(handle, spec)
    return spec


def repositioned(handle):
    spec = fixed_chair(handle)
    result = bake(handle, 'Sit on chair obj.fixture-chair')
    check_chair(handle, result)
    assert abs(result['interaction_surface'].height - .49) < 1e-8
    assert scene_snapshot(handle.scene).objects == (spec,)
    return result


def table(handle):
    context = bpy.context
    context.view_layer.update()
    right, forward = ((handle.rig.matrix_world.to_3x3() @ vec).normalized()
                      for vec in (handle.right, handle.forward))
    origin = handle.rig.matrix_world @ handle.bones['Hips'].head
    shoulder = handle.rig.matrix_world @ handle.bones['RightArm'].head
    center = origin + right * .54 + forward * .35
    height = shoulder.z - .23
    add(handle, props.ObjectSpec('obj.fixture-table', 1, 'table', (.28, .34, height),
                                props.Placement((center.x, center.y, 0)), 'material.default', True,
                                props.RequestProvenance(('table',), 'scene_add')))
    result = bake(handle, 'Put your right hand on the table while looking left')
    assert result['review']['passed']
    assert 'right.palm' in result['samples'][-1]['active_support_anchors']
    print('OBJECT_TABLE_PASSED', result['frames'], result['review']['metrics'], flush=True)
    return result


def cancel(handle):
    main.generate(bpy.context, 'Wave once')
    scene = handle.scene
    old_action = handle.rig.animation_data.action
    old_frame = scene.frame_current
    old_props = scene_snapshot(scene)
    request = plan_object_request(handle, 'Sit on a chair', bpy.context)
    builder = interaction_frames(handle, request, main._state['plan'], lambda _: None,
                                 cancelled=lambda: False, approximate=False)
    try:
        next(builder)
        assert handle.rig.animation_data.action != old_action
    finally:
        builder.close()
    assert handle.rig.animation_data.action == old_action
    assert scene_snapshot(scene) == old_props and scene.frame_current == old_frame
    assert not any(obj.get('avatar_prop_object_id') for obj in bpy.data.objects)
    print('OBJECT_CANCELLATION_PASSED', flush=True)


def fail_solver(handle):
    main.generate(bpy.context, 'Wave once')
    scene = handle.scene
    scene.frame_set(9)
    old_action = handle.rig.animation_data.action
    before = scene_snapshot(scene)
    with patch.object(FragmentAdapter, 'step', side_effect=RuntimeError('injected solver failure')):
        try:
            bake(handle, 'Sit on a chair')
        except RuntimeError as error:
            assert str(error) == 'injected solver failure'
        else:
            raise AssertionError('The solver failure did not propagate')
    assert handle.rig.animation_data.action == old_action and scene.frame_current == 9
    assert scene_snapshot(scene) == before
    assert not any(obj.get('avatar_prop_object_id') for obj in bpy.data.objects)
    print('OBJECT_SOLVER_ROLLBACK_PASSED', flush=True)


def stale(handle):
    spec = fixed_chair(handle)
    before = scene_snapshot(handle.scene)
    request = plan_object_request(handle, 'Sit on chair obj.fixture-chair', bpy.context)
    changed = replace(spec, dimensions=(.46, .46, 1.), version=2)
    commit_candidate_objects(update_objects(handle.scene, props.ScenePatch('resize', before.revision,
                                                                           update=(changed,))))
    pending = interaction_frames(handle, request, main._state['plan'], lambda _: None,
                                 cancelled=lambda: False, approximate=False)
    try:
        next(pending)
    except MotionContractError as error:
        assert error.code == 'STALE_REVISION'
    else:
        pending.close()
        raise AssertionError('The old object binding was accepted')
    assert scene_snapshot(handle.scene).objects == (changed,)
    print('OBJECT_STALE_REVISION_PASSED', flush=True)


def gesture(handle):
    main.generate(bpy.context, 'Sit on a chair')
    prior = main._state['recipe_playback']
    with patch.object(main, 'commit_result', wraps=main.commit_result) as commit:
        main.generate(bpy.context, 'Look left')
    current = main._state['recipe_playback']
    assert current.object_support == prior.object_support
    assert len(current.measurements) > len(prior.measurements)
    before = prior.measurements[-1]
    after = current.measurements[-1]
    held = {anchor.anchor_id: anchor for anchor in before.contact_anchors}
    for measurement in current.measurements[len(prior.measurements) - 1:]:
        assert {anchor.anchor_id: anchor for anchor in measurement.contact_anchors} == held
        assert set(measurement.active_contacts) == set(before.active_contacts)
    start = {control.control_id: control.value for control in before.measured_controls}
    finish = {control.control_id: control.value for control in after.measured_controls}
    yaw_change = finish['head.yaw'] - start['head.yaw']
    assert 20 <= yaw_change <= 30, yaw_change
    print('OBJECT_SEATED_GESTURE_PASSED', len(current.measurements), 'head_yaw_change_deg', yaw_change, flush=True)
    return commit.call_args.args[2]


def obstructed(handle):
    # Rotate the chair so its back obstructs the measured descent.
    spec = fixed_chair(handle, height=.45, shift=0)
    q = spec.placement.orientation
    reversed_yaw = (-q[3], 0, 0, q[0])
    changed = replace(spec, placement=replace(spec.placement, orientation=reversed_yaw), version=2)
    snapshot = scene_snapshot(handle.scene)
    commit_candidate_objects(update_objects(handle.scene, props.ScenePatch('block', snapshot.revision,
                                                                           update=(changed,))))
    old_action = handle.rig.animation_data.action
    try:
        bake(handle, 'Sit on chair obj.fixture-chair')
    except PlanError as error:
        report = error.review
        assert report['metrics']['prop_support_max_gap_m'] <= .003
        assert any(issue['kind'] == 'object_collision' and issue['proxy_id'].endswith('.back.proxy')
                   for issue in report['issues'])
    else:
        raise AssertionError('The chair back obstruction was accepted')
    assert handle.rig.animation_data.action == old_action
    assert scene_snapshot(handle.scene).objects == (changed,)
    print('OBJECT_CHAIR_BACK_REJECTED', flush=True)


def unreachable(handle):
    add(handle, props.ObjectSpec('obj.fixture-table', 1, 'table', (.5, .5, 1.),
                                props.Placement((4., 1., 0.)), 'material.default', True,
                                props.RequestProvenance(('table',), 'scene_add')))
    old_action = handle.rig.animation_data.action
    try:
        bake(handle, 'Put your right hand on the table')
    except PlanError as error:
        assert 'unreachable' in str(error) or 'beyond this avatar' in str(error)
    else:
        raise AssertionError('The unreachable table was accepted')
    assert handle.rig.animation_data.action == old_action
    print('OBJECT_TABLE_UNREACHABLE_REJECTED', flush=True)


CASES = {'chair': chair, 'repositioned': repositioned, 'table': table, 'cancel': cancel,
         'stale': stale, 'fail-solver': fail_solver, 'gesture': gesture, 'obstructed': obstructed,
         'unreachable': unreachable}


def run_case(rig, case):
    assert rig in ('demo', 'mixamo', 'default') and case in CASES
    with patch.object(main, '_default_avatar', return_value={
            'demo': ROOT / 'absent-demo.fbx', 'mixamo': ROOT / 'Hip Hop Mixamo.fbx',
            'default': main._default_avatar(),
    }[rig]):
        main.main()
    handle = main._state['avatar']
    return handle, CASES[case](handle)


if __name__ == '__main__':
    run_case(*sys.argv[sys.argv.index('--') + 1:])
