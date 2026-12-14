"""Verify evaluated Blender skin, static props, and collision rollback on both rigs."""
from pathlib import Path
import sys

import bpy
import numpy as np
import json
import math
from mathutils import Quaternion, Vector

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests'), str(ROOT)]

from avatar_app import scene_contracts as data
from avatar_app.blender.avatar import discard_avatar, import_avatar
from avatar_app.blender.collision_bounds import BlenderSweepBounds
from avatar_app.blender.demo import create_demo_avatar
from avatar_app.blender.motion import build_action, linear_keys
from avatar_app.blender.object_collision import (
    AcquiredSupport, BlenderCollisionReview, capture_blender_sample, prepare_collision_scene, review_object_collisions,
    review_swept_interval,
)
from avatar_app.blender.objects import build_objects, commit_candidate_objects, scene_snapshot, update_objects
from avatar_app.blender.scene import prepare_preview
from avatar_app.models import PlanError
from avatar_app.planning.presets import preset_plan


def prop(name, kind, size, position, version=1):
    return data.ObjectSpec(f'obj.{name}', version, kind, size, data.Placement(tuple(map(float, position))),
                           'material.ochre', True, data.RequestProvenance(('c1',), 'interaction'))


def offset_avatar(handle, translation):
    for obj in handle.objects:
        if obj.parent is None and obj.type in ('MESH', 'ARMATURE', 'EMPTY'):
            obj.location += Vector(translation)
    bpy.context.view_layer.update()


def geometry(rig):
    handle = create_demo_avatar() if rig == 'demo' else import_avatar(str(ROOT / 'Hip Hop Mixamo.fbx'))
    prepare_preview(handle)
    bpy.context.view_layer.update()
    initial = capture_blender_sample(handle, .5)
    # Put a generated thin platform across an actual skin face in the torso.
    hips = np.asarray(handle.rig.matrix_world @ handle.bones['Hips'].head)
    skin = np.concatenate(tuple(mesh.vertices[mesh.triangles].mean(axis=1) for mesh in initial.meshes))
    center = skin[np.argmin(np.linalg.norm(skin - hips, axis=1))]
    fixture = prop('thin-panel', 'platform', (.11, .13, .024), center - (0, 0, .012))
    candidate = build_objects(handle.scene, (fixture,), base_revision=0, transaction_id='geometry')
    commit_candidate_objects(candidate)
    prepared = prepare_collision_scene(scene_snapshot(handle.scene))
    middle = review_object_collisions((initial,), prepared)
    assert middle.status == 'collision', middle
    assert middle.issues[0].proxy_id == 'obj.thin-panel.deck.proxy'

    shift = max(float(np.max(np.abs(mesh.vertices[:, 0] - center[0]))) for mesh in initial.meshes) + .25
    offset_avatar(handle, (-shift, 0, 0))
    start = capture_blender_sample(handle, 0)
    offset_avatar(handle, (2 * shift, 0, 0))
    finish = capture_blender_sample(handle, 1)
    for a, b, expected in zip(start.meshes, finish.meshes, initial.meshes, strict=True):
        assert np.max(np.abs((a.vertices + b.vertices) / 2 - expected.vertices)) < 2e-6
    assert review_object_collisions((start,), prepared).passed
    assert review_object_collisions((finish,), prepared).passed
    sweep = review_swept_interval(start, finish, prepared, interpolation='linear_vertices')
    assert sweep.status == 'collision' and sweep.coverage.refinements > 0, sweep
    offset_avatar(handle, (0, 2., 0))
    high = capture_blender_sample(handle, 1)
    offset_avatar(handle, (-2 * shift, 0, 0))
    low = capture_blender_sample(handle, 0)
    near = review_swept_interval(low, high, prepared, interpolation='linear_vertices')
    assert near.passed, near
    print('OBJECT_COLLISION_NATIVE', rig, middle.issues[0].method, sweep.issues[0].interval_s,
          sweep.coverage, near.status, flush=True)


def transaction():
    handle = create_demo_avatar()
    prepare_preview(handle)
    wave = preset_plan('wave')
    build_action(handle, wave)
    old = handle.rig.animation_data.action
    handle.scene.frame_set(9)
    base = scene_snapshot(handle.scene)
    giant = prop('rollback', 'box', (3, 3, 3), (0, 0, -.2))

    def stage():
        return build_objects(handle.scene, (giant,), base_revision=base.revision, transaction_id='review')

    for cancelled, expected in ((lambda: False, 'object_collision'), (lambda: True, None)):
        candidate = stage()
        reviewer = BlenderCollisionReview(prepare_collision_scene(candidate.snapshot),
                                          candidate=candidate, cancelled=cancelled)
        try:
            build_action(handle, wave, object_review=reviewer)
        except InterruptedError:
            assert expected is None
        except PlanError as failure:
            issue = next(issue for issue in failure.review['issues'] if issue['kind'] == expected)
            assert issue['object_id'] == giant.object_id and issue['measured'] is None
        else:
            raise AssertionError('Collision/cancelled candidate unexpectedly committed')
        assert handle.rig.animation_data.action == old
        assert handle.scene.frame_current == 9
        assert scene_snapshot(handle.scene) == base
        assert not any(obj.get('avatar_prop_object_id') == giant.object_id for obj in bpy.data.objects)
    candidate = stage()
    reviewer = BlenderCollisionReview(prepare_collision_scene(candidate.snapshot), candidate=candidate)
    try:
        experimental = build_action(handle, wave, allow_experimental=True, object_review=reviewer)
        assert experimental['experimental'] and not experimental['review']['passed']
        assert experimental['review']['metrics']['prop_collision_status'] == 'collision'
        assert old.name in bpy.data.actions and scene_snapshot(handle.scene) == base
    finally:
        reviewer.discard()
    assert not any(obj.get('avatar_prop_object_id') == giant.object_id for obj in bpy.data.objects)
    print('OBJECT_COLLISION_ROLLBACK_PASSED', flush=True)


def seated():
    from blender_support_body import body_fixture

    handle, _, _, pad, _ = body_fixture('demo', 'pelvis')
    seat = prop('pelvis-stool', 'stool', (.20, .20, pad.height + .026), (*pad.center, 0))
    candidate = build_objects(handle.scene, (seat,), base_revision=0, transaction_id='seated')
    surface, = candidate.surfaces
    commit_candidate_objects(candidate)
    prepared = prepare_collision_scene(candidate.snapshot)

    def parts(obj, mesh):
        return ('pelvis.patch' if obj.name == 'Pelvis' else 'body',) * len(mesh.loop_triangles)

    denied = capture_blender_sample(handle, 0, part_labels=parts)
    assert review_object_collisions((denied,), prepared).status == 'collision'
    contact = AcquiredSupport('pelvis.patch', surface.surface_id, 1, 'pelvis')
    sample = capture_blender_sample(handle, 0, contacts=(contact,), part_labels=parts)
    report = review_object_collisions((sample,), prepared)
    assert report.passed, report
    print('OBJECT_COLLISION_SEATED_CONTACT_PASSED', flush=True)


def clear_bake(rig_name):
    handle = create_demo_avatar() if rig_name == 'demo' else import_avatar(str(ROOT / 'Hip Hop Mixamo.fbx'))
    prepare_preview(handle)
    fixture = prop('beside-avatar', 'box', (.18, .18, .45), (1.25, 0, .45))
    candidate = build_objects(handle.scene, (fixture,), base_revision=0, transaction_id='bounded-wave')
    review = BlenderCollisionReview(prepare_collision_scene(candidate.snapshot), candidate=candidate)
    try:
        result = build_action(handle, preset_plan('wave'), object_review=review)
    except PlanError as error:
        diagnostic = getattr(error, 'review', {})
        print('BOUND_REVIEW_FAILURE', diagnostic.get('metrics'), diagnostic.get('issues', [])[:2], flush=True)
        raise
    finally:
        review.discard()
    coverage = result['review']['metrics']['prop_collision_coverage']
    assert result['review']['passed'] and coverage['intervals'] == result['frames'] - 1
    print('BOUNDED_WAVE_CLEAR', rig_name, coverage, flush=True)


def curved_interval():
    handle = create_demo_avatar()
    prepare_preview(handle)
    rig, scene = handle.rig, handle.scene
    bone = handle.bones['RightForeArm']
    bone.rotation_mode = 'QUATERNION'
    for frame, angle in ((1, -70), (2, 70)):
        bone.rotation_quaternion = Quaternion((0, 0, 1), math.radians(angle))
        bone.keyframe_insert('rotation_quaternion', frame=frame)
    linear_keys(rig.animation_data.action)
    scene.frame_set(1, subframe=.5)
    mesh_index = next(i for i, obj in enumerate(handle.objects) if obj.name == 'RightHand')
    middle = capture_blender_sample(handle, .5 / 30)
    hand = next(mesh for mesh in middle.meshes if mesh.mesh_id == f'avatar.mesh.{mesh_index}')
    center = hand.vertices[hand.triangles[0]].mean(axis=0)
    fixture = prop('arc-target', 'box', (.035, .035, .035), center - (0, 0, .0175))
    candidate = build_objects(scene, (fixture,), base_revision=0, transaction_id='curved')
    commit_candidate_objects(candidate)
    collision = prepare_collision_scene(candidate.snapshot)
    certificate = BlenderSweepBounds(handle, 2)
    bounds = certificate.interval(0)
    endpoints = []
    for frame in (1, 2):
        scene.frame_set(frame)
        sample = capture_blender_sample(handle, (frame - 1) / 30)
        assert review_object_collisions((sample,), collision).passed
        endpoints.append(sample)
    for position in (.1, .25, .5, .75, .9):
        scene.frame_set(1, subframe=position)
        sample = capture_blender_sample(handle, position / 30)
        for actual, first, last, bound in zip(sample.meshes, endpoints[0].meshes, endpoints[1].meshes,
                                             bounds, strict=True):
            pad = bound.padding(1)[:, None]
            assert np.all(actual.vertices >= np.minimum(first.vertices, last.vertices) - pad)
            assert np.all(actual.vertices <= np.maximum(first.vertices, last.vertices) + pad)
    report = BlenderCollisionReview(collision)(handle, 2, 30)
    assert report.status == 'collision' and report.coverage.refinements > 0, report
    assert report.issues[0].interval_s == (.5 / 30, .5 / 30), report
    print('CURVED_SUBFRAME_WITNESS', report.issues[0].interval_s, report.coverage, flush=True)

    # Shift the prop just off the active hand's pose envelope. The body still
    # uses the same keyed motion and the reviewer must prove its clearance.
    near = prop('arc-target', 'box', (.035, .035, .035), center + (0, 0, .11), version=2)
    current = update_objects(scene, data.ScenePatch('miss', candidate.snapshot.revision, update=(near,)))
    commit_candidate_objects(current)
    collision = prepare_collision_scene(current.snapshot)
    near_miss = BlenderCollisionReview(collision)(handle, 2, 30)
    assert near_miss.passed, near_miss
    print('CURVED_NEAR_MISS_CLEAR', near_miss.coverage, flush=True)

    # Unsupported interpolation must preserve the previous fail-closed behavior.
    animation = rig.animation_data
    curve = animation.action.layers[0].strips[0].channelbag(animation.action_slot).fcurves[0]
    curve.keyframe_points[0].interpolation = 'BEZIER'
    uncertified = BlenderCollisionReview(collision)(handle, 2, 30)
    assert uncertified.status == 'uncertain', uncertified
    assert any(issue.method == 'uncertified-motion-path' for issue in uncertified.issues)
    discard_avatar(handle)


def archived_root(rig_name):
    from tools import artifact_store as store
    from tools.artifact_bundle import validate_manifest

    directory = ROOT / 'artifacts' / 'stages' / '13.1' / rig_name
    manifest, _, _ = validate_manifest(directory)
    saved = json.loads((directory / 'result.json').read_text(encoding='utf-8'))
    handle = store.open_preview(directory)
    handle.objects[:] = [obj for obj in handle.objects if obj.type != 'MESH'
                         or (obj.name != 'Preview floor' and not obj.get('avatar_seat'))]
    original = data.loads(data.ObjectSpec, json.dumps(saved['fixture']))
    candidate = build_objects(handle.scene, (original,), base_revision=0, transaction_id='root-witness')
    commit_candidate_objects(candidate)
    frames = len(manifest['expected_frames'])
    certificate = BlenderSweepBounds(handle, frames)
    assert certificate.root_dynamic
    witness = BlenderCollisionReview(prepare_collision_scene(candidate.snapshot))(handle, frames, 30)
    assert witness.status == 'collision'
    assert not any(issue.method == 'uncertified-motion-path' for issue in witness.issues), witness
    position = tuple(a + b for a, b in zip(original.placement.position, (0, 1.5, 0), strict=True))
    relocated = prop(original.object_id.removeprefix('obj.'), original.kind, original.dimensions,
                     position, version=2)
    pending = update_objects(handle.scene, data.ScenePatch('root-near', candidate.snapshot.revision,
                                                            update=(relocated,)))
    commit_candidate_objects(pending)
    clear = BlenderCollisionReview(prepare_collision_scene(pending.snapshot))(handle, frames, 30)
    assert clear.passed, clear
    print('BOUNDED_ARCHIVED_ROOT', rig_name, witness.coverage, clear.coverage, flush=True)


if __name__ == '__main__':
    choice, = sys.argv[sys.argv.index('--') + 1:]
    if choice == 'transaction':
        transaction()
    elif choice == 'seated':
        seated()
    elif choice == 'curved':
        curved_interval()
    elif choice in ('wave-demo', 'wave-mixamo'):
        clear_bake(choice.removeprefix('wave-'))
    elif choice in ('root-demo', 'root-mixamo'):
        archived_root(choice.removeprefix('root-'))
    elif choice in ('demo', 'mixamo'):
        geometry(choice)
    else:
        raise ValueError(f'Unsupported collision test: {choice}')
