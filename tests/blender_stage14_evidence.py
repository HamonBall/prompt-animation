"""Save and render reviewed object interactions using the shared v2 writer."""

import json
from pathlib import Path
import sys

import bpy
import numpy as np
from mathutils import Matrix

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'tests')]

from avatar_app import scene_contracts as props
from avatar_app.blender.geometry import mesh_points
from avatar_app.blender.objects import build_objects, commit_candidate_objects, discard_scene_objects, scene_snapshot
from blender_object_interaction import run_case
from tools import artifact_store as store
from tools.artifact_bundle import static_identity, validate_manifest, write_bundle
from tools.blender_artifact_worker import signature
from tools.render_root_motion import render_view
from tools.storage_policy import ARTIFACTS, confined


OUT = ARTIFACTS / 'stages' / '14' / 'motion'
VIEWS = ('front', 'side')
WIDTH = 88
CASES = ('chair', 'repositioned', 'gesture', 'table')


def save(rig, case, out):
    if (out / store.MANIFEST).exists():
        raise FileExistsError(f'Confirm the existing evidence identity before replacing {out}')
    handle, result = run_case(rig, case)
    review = result['review']
    assert review['passed'] and review['metrics']['prop_collision_status'] == 'clear'
    snapshot = scene_snapshot(handle.scene)
    assert len(snapshot.objects) == 1
    discard_scene_objects(handle.scene)
    handle.scene.frame_set(1)
    source = signature()
    asset_id, _ = static_identity(source)
    asset = ARTIFACTS / 'assets' / asset_id / 'avatar.blend'
    if not asset.is_file():
        raise RuntimeError(f'The reviewed rig does not match an existing shared asset: {asset_id}')
    samples = [{key: value for key, value in row.items()
                if key in ('frame', 'time_s', 'active_support_anchors', 'support_skin_gaps_m',
                           'contacts', 'floor_m', 'checked_goal_ids')}
               for row in result['samples']]
    with store.producer_lease(out):
        store.atomic_json(out / 'result.json',
                          {'rig': rig, 'case': case, 'review': review, 'samples': samples,
                           'scene_snapshot': json.loads(props.dumps(snapshot)),
                           'harness_sha256': store.digest(Path(__file__)),
                           'fixture_sha256': store.digest(ROOT / 'tests' / 'blender_object_interaction.py')},
                          compact=True)
        store.write_source_identity(out, rig)
        manifest, _ = write_bundle(out, source_signature=source)
        assert manifest['asset']['sha256'] == store.digest(asset)
        store.write_manifest(out, handle.scene, metadata={'case': case, 'rig': rig})
    print('OBJECT_INTERACTION_SAVED', rig, case, len(samples), flush=True)


def render(rig, case, out):
    with store.producer_lease(out):
        manifest, _, motion = validate_manifest(out)
        result = json.loads((out / 'result.json').read_text(encoding='utf-8'))
        assert result['harness_sha256'] == store.digest(Path(__file__))
        assert result['fixture_sha256'] == store.digest(ROOT / 'tests' / 'blender_object_interaction.py')
        assert manifest['inputs'] == store.input_identity(out)
        assert result['review']['passed']
        frames = manifest['expected_frames']
        assert frames == [row['frame'] for row in result['samples']]
        handle = store.open_preview(out)
        scene = handle.scene
        snapshot = props.loads(props.SceneSnapshot, json.dumps(result['scene_snapshot']))
        candidate = build_objects(scene, snapshot.objects, base_revision=0, transaction_id='evidence')
        ranges = []
        for item in candidate.objects_by_part.values():
            points = np.asarray([tuple(item.matrix_world @ item.data.vertices[index].co)
                                 for index in range(len(item.data.vertices))])
            ranges.append((points.min(axis=0), points.max(axis=0)))
        commit_candidate_objects(candidate)
        skin = [obj for obj in handle.objects if obj.type == 'MESH'
                and any(modifier.type == 'ARMATURE' and modifier.object == handle.rig
                        for modifier in obj.modifiers)]
        assert skin, 'The saved motion lacks visible armature skin'
        for frame in frames:
            scene.frame_set(frame)
            graph = bpy.context.evaluated_depsgraph_get()
            for obj in skin:
                points = mesh_points(obj, graph)
                ranges.append((points.min(axis=0), points.max(axis=0)))
        ranges = np.asarray(ranges)
        bounds = (ranges[:, 0].min(axis=0), ranges[:, 1].max(axis=0))
        transform = handle.rig.matrix_world.to_3x3().normalized()
        basis = Matrix(tuple(transform @ vec for vec in (handle.right, handle.forward, handle.up))).transposed()
        views = {}
        for label in VIEWS:
            camera = render_view(handle, None, out, label, bounds, view_basis=basis, width=WIDTH)
            views[label] = {**camera, 'frame_hashes': [store.digest(out / label / f'{frame:04d}.png')
                                                      for frame in frames],
                            'sheet_sha256': store.digest(out / f'{label}-sheet.png')}
        assert store.digest(motion) == manifest['motion']['sha256']
        store.write_manifest(out, scene, views=views, complete=True)
    print('OBJECT_INTERACTION_RENDERED', rig, case, len(frames), flush=True)


if __name__ == '__main__':
    action, rig_name, case_name = sys.argv[sys.argv.index('--') + 1:]
    assert action in ('save', 'render') and rig_name in ('demo', 'mixamo') and case_name in CASES
    {'save': save, 'render': render}[action](rig_name, case_name, confined(OUT / rig_name / case_name, OUT))
