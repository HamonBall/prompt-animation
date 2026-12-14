"""Save and reopen a short diagnostic skin translation on each existing rig asset."""
from dataclasses import asdict
import json
from pathlib import Path
import sys

import bpy
from mathutils import Matrix, Vector
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests'), str(ROOT)]

from avatar_app import scene_contracts as data
from avatar_app.blender.motion import linear_keys
from avatar_app.blender.object_collision import (
    capture_blender_sample, prepare_collision_scene, review_object_collisions, review_swept_interval,
)
from avatar_app.blender.objects import build_objects, commit_candidate_objects
from blender_object_collision import prop
from tools import artifact_store as store
from tools.artifact_bundle import validate_manifest, write_bundle
from tools.blender_artifact_worker import signature
from tools.render_root_motion import render_view
from tools.storage_policy import ARTIFACTS, MiB, enforce


STAGE = ARTIFACTS / 'stages' / '13.1'
RIGS = ('demo', 'mixamo')
FRAMES = tuple(range(1, 18))
VIEWS = ('front', 'side')


def _read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _open(out):
    handle = store.open_preview(out)
    environment = tuple(obj for obj in handle.objects if obj.type == 'MESH'
                        and (obj.name == 'Preview floor' or obj.get('avatar_seat')))
    for obj in environment:
        handle.objects.remove(obj)
        handle.environment.append(obj)
    return handle


def _bounds(sample):
    return [np.min([mesh.vertices.min(axis=0) for mesh in sample.meshes], axis=0).tolist(),
            np.max([mesh.vertices.max(axis=0) for mesh in sample.meshes], axis=0).tolist()]


def _fixture(handle):
    scene = handle.scene
    phase = FRAMES[len(FRAMES) // 2]
    original = capture_blender_sample(handle, (phase - 1) / 30)
    hips = np.asarray(handle.rig.matrix_world @ handle.bones['Hips'].head)
    skin = np.concatenate(tuple(mesh.vertices[mesh.triangles].mean(axis=1) for mesh in original.meshes))
    center = skin[np.argmin(np.linalg.norm(skin - hips, axis=1))]
    fixture = prop('witness-panel', 'platform', (.43, .16, .08), center - (0, 0, .04))
    reach = max(float(np.max(np.abs(mesh.vertices[:, 0] - center[0]))) for mesh in original.meshes) + .4
    rig = handle.rig
    pose = {bone.name: bone.matrix_basis.copy() for bone in rig.pose.bones}
    location = rig.location.copy()
    parent = rig.parent.matrix_world @ rig.matrix_parent_inverse if rig.parent else Matrix.Identity(4)
    step = parent.to_3x3().inverted() @ Vector((reach, 0, 0))
    rig.animation_data_clear()
    for bone in rig.pose.bones:
        bone.matrix_basis = pose[bone.name]
    for sign, frame in ((-1, FRAMES[0]), (1, FRAMES[-1])):
        rig.location = location + sign * step
        rig.keyframe_insert(data_path='location', frame=frame)
    linear_keys(rig.animation_data.action)
    scene.frame_start, scene.frame_end = FRAMES[0], FRAMES[-1]
    scene.render.fps, scene.render.fps_base = 30, 1
    samples = []
    for frame in FRAMES:
        scene.frame_set(frame)
        samples.append(capture_blender_sample(handle, (frame - 1) / 30))
    # Author the continuous path via linear object translation. Verify Blender
    # evaluated the same linear vertex trajectory at each retained frame.
    for index, sample in enumerate(samples):
        fraction = index / (len(samples) - 1)
        for observed, first, last in zip(sample.meshes, samples[0].meshes, samples[-1].meshes, strict=True):
            expected = (1 - fraction) * first.vertices + fraction * last.vertices
            assert np.max(np.abs(observed.vertices - expected)) < 3e-6
    collision = prepare_collision_scene(data.SceneSnapshot(1, (fixture,)))
    assert review_object_collisions((samples[0],), collision).passed
    assert review_object_collisions((samples[-1],), collision).passed
    sweep = review_swept_interval(samples[0], samples[-1], collision, interpolation='linear_vertices')
    full = review_object_collisions(samples, collision, interpolation='linear_vertices')
    assert sweep.status == full.status == 'collision'
    assert sweep.coverage.refinements > 0 and not full.resource_limited
    scene.frame_set(1)
    return fixture, samples, sweep, full


def numeric(rig, *, probe=False):
    source = ARTIFACTS / 'stages' / '11' / 'native-preview' / rig / 'elbow'
    source_manifest, _, _ = validate_manifest(source)
    if not probe:
        out = STAGE / rig
        if (out / store.MANIFEST).is_file():
            saved, _, _ = validate_manifest(out)
            result = _read(out / 'result.json')
            assert saved['inputs'] == store.input_identity(out)
            assert result['status'] == 'collision'
            assert result['harness_sha256'] == store.digest(Path(__file__))
            assert result['source_motion_sha256'] == source_manifest['motion']['sha256']
            assert result['source_asset_sha256'] == saved['asset']['sha256'] == source_manifest['asset']['sha256']
            print('EVIDENCE_RESULT {"reused":true}', flush=True)
            return
    handle = _open(source)
    fixture, samples, sweep, full = _fixture(handle)
    before = signature()
    # Refuse to allocate a replacement packed avatar: the known immutable
    # source asset must exactly match today's geometry/resource signature.
    assert before['asset_exact'] == source_manifest['asset']['content_hash'], (
        before['asset_exact'], source_manifest['asset']['content_hash'])
    if not probe:
        enforce(out, growth=8 * MiB, temporary=0)
        with store.producer_lease(out):
            result = {
                'rig': rig, 'fixture': json.loads(data.dumps(fixture)),
                'bounds': [_bounds(sample) for sample in samples], 'frames': list(FRAMES),
                'sweep': asdict(sweep), 'full': asdict(full), 'status': full.status,
                'source_asset_sha256': source_manifest['asset']['sha256'],
                'source_motion_sha256': source_manifest['motion']['sha256'],
                'harness_sha256': store.digest(Path(__file__)),
            }
            store.atomic_json(out / 'result.json', result)
            store.write_source_identity(out, rig)
            manifest, _ = write_bundle(out, source_signature=before)
            assert manifest['asset']['sha256'] == source_manifest['asset']['sha256']
            store.write_manifest(out, handle.scene, metadata={'case': 'diagnostic collision sweep'}, complete=False)
    print('COLLISION_EVIDENCE_NUMERIC', rig, full.coverage, full.status, sweep.issues[0].interval_s, flush=True)


def _verify_playback(handle, result):
    for frame, expected in zip(FRAMES, result['bounds'], strict=True):
        handle.scene.frame_set(frame)
        measured = _bounds(capture_blender_sample(handle, (frame - 1) / 30))
        assert np.max(np.abs(np.asarray(measured) - expected)) < 3e-6, (frame, measured, expected)


def render(rig):
    out = STAGE / rig
    if store.render_complete(out, VIEWS):
        print('EVIDENCE_RESULT {"reused":true}', flush=True)
        return
    with store.producer_lease(out):
        manifest, _, motion = validate_manifest(out)
        result = _read(out / 'result.json')
        assert result['status'] == 'collision'
        assert result['harness_sha256'] == store.digest(Path(__file__))
        assert manifest['inputs'] == store.input_identity(out)
        assert manifest['expected_frames'] == list(FRAMES)
        assert manifest['asset']['sha256'] == result['source_asset_sha256']
        handle = _open(out)
        _verify_playback(handle, result)
        fixture = data.loads(data.ObjectSpec, json.dumps(result['fixture']))
        candidate = build_objects(handle.scene, (fixture,), base_revision=0, transaction_id='visual')
        commit_candidate_objects(candidate)
        hull = [np.min([pair[0] for pair in result['bounds']], axis=0),
                np.max([pair[1] for pair in result['bounds']], axis=0)]
        transform = handle.rig.matrix_world.to_3x3().normalized()
        basis = Matrix(tuple(transform @ direction for direction in (handle.right, handle.forward, handle.up))).transposed()
        views = {}
        for label in VIEWS:
            camera = render_view(handle, None, out, label, hull, view_basis=basis, width=128)
            frame_hashes = [store.digest(out / label / f'{frame:04d}.png') for frame in FRAMES]
            views[label] = {**camera, 'frame_hashes': frame_hashes,
                            'sheet_sha256': store.digest(out / (label + '-sheet.png'))}
        assert store.digest(motion) == manifest['motion']['sha256']
        store.write_manifest(out, handle.scene, views=views, complete=True)
        print('COLLISION_EVIDENCE_RENDERED', rig, len(FRAMES), flush=True)


if __name__ == '__main__':
    operation, rig = sys.argv[sys.argv.index('--') + 1:]
    if rig not in RIGS or operation not in ('probe', 'numeric', 'render'):
        raise ValueError('Unsupported object collision evidence command')
    if operation == 'render':
        render(rig)
    else:
        numeric(rig, probe=operation == 'probe')
