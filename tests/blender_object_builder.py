"""Native Stage 13 regressions. Run in Blender background with no artifact output."""
from dataclasses import replace
import json
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import bpy
from mathutils import Quaternion, Vector

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from avatar_app import scene_contracts as data
from avatar_app.blender import objects as builder
from avatar_app.blender.avatar import discard_avatar
from avatar_app.blender.demo import create_demo_avatar
from avatar_app.blender.scene import prepare_preview, resolve_seat
from avatar_app.motion import Surface
from avatar_app.movement_library.contracts import MotionContractError


def spec(kind, index=0, size=(.6, .6, .6), *, position=(0, 0, 0), orientation=data.IDENTITY,
         material='material.oak'):
    return data.ObjectSpec(f'obj.test.{kind}.{index}', 1, kind, size,
                           data.Placement(position, orientation), material, True,
                           data.RequestProvenance(('c1',), 'scene_add'))


def counts():
    return tuple(len(items) for items in (bpy.data.collections, bpy.data.objects,
                                          bpy.data.meshes, bpy.data.materials))


class BlenderObjectTests(unittest.TestCase):
    def setUp(self):
        self.previous = bpy.context.window.scene
        self.scene = bpy.data.scenes.new('Stage 13 verification')
        bpy.context.window.scene = self.scene

    def tearDown(self):
        builder.discard_scene_objects(self.scene)
        bpy.context.window.scene = self.previous
        bpy.data.scenes.remove(self.scene)

    def stage(self, specs, transaction='test'):
        return builder.build_objects(self.scene, specs, base_revision=builder.scene_snapshot(self.scene).revision,
                                     transaction_id=transaction)

    def update(self, *, update=(), remove=()):
        return builder.update_objects(self.scene, data.ScenePatch(
            'edit', builder.scene_snapshot(self.scene).revision, update=update, remove=remove))

    def assert_code(self, code, function, *args, **kwargs):
        with self.assertRaises(MotionContractError) as error:
            function(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def test_geometry_support_and_proxy_correspondence(self):
        yaw = Quaternion((0, 0, 1), math.radians(37))
        pitch = Quaternion((1, 0, 0), .3)
        specs = (
            spec('chair', size=(.6, .5, .9), position=(1, -2, .1), orientation=tuple(yaw.normalized())),
            spec('table', size=(1.2, .75, .8), position=(2, 1, 0)),
            spec('platform', size=(1.6, 1, .2), position=(-1, .3, .2), orientation=tuple(pitch.normalized())),
            spec('stool'), spec('box', size=(.4, .6, .3)), spec('plane', size=(.8, .9)),
            spec('sphere'), spec('cylinder', size=(.6, .6, .9)),
        )
        candidate = self.stage(specs)
        self.assertEqual(len(self.scene.objects), 0)
        self.assertEqual(len(candidate.descriptions), 8)
        self.assertEqual(len(candidate.collision_proxies), 21)
        self.assertEqual(len(candidate.surfaces), 7)
        builder.commit_candidate_objects(candidate)
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        worst_dimensions = worst_center = worst_top_plane = 0.
        triangles = 0
        for description in candidate.descriptions:
            for proxy in description.collision_proxies:
                obj = candidate.objects_by_part[proxy.visible_part_id].evaluated_get(graph)
                self.assertEqual(obj.get('avatar_prop_object_id'), proxy.object_id)
                self.assertEqual(obj.get('avatar_prop_version'), proxy.object_version)
                self.assertEqual(obj.get('avatar_prop_part_id'), proxy.visible_part_id)
                mesh = obj.data
                mesh.calc_loop_triangles()
                triangles += len(mesh.loop_triangles)
                for axis in range(3):
                    coordinates = [v.co[axis] for v in mesh.vertices]
                    worst_dimensions = max(worst_dimensions, abs(min(coordinates) - proxy.local_min[axis]),
                                           abs(max(coordinates) - proxy.local_max[axis]))
                worst_center = max(worst_center, (obj.matrix_world.translation - Vector(proxy.placement.position)).length)
                self.assertTrue(all(face.area > 0 for face in mesh.polygons))
            for surface in description.surfaces:
                obj = candidate.objects_by_part[surface.visible_part_id].evaluated_get(graph)
                vertices = [v.co for v in obj.data.vertices]
                local_max = max(v.z for v in vertices)
                normal = Vector(surface.normal)
                center = Vector(surface.placement.position)
                offsets = [obj.matrix_world @ v - center for v in vertices if v.z == local_max]
                worst_top_plane = max(worst_top_plane, *(abs(offset.dot(normal)) for offset in offsets))
                if description.spec.kind == 'chair':
                    rotation = Quaternion(surface.placement.orientation).inverted()
                    # The seat top's physical boundary includes an 8% rear strip under the back.
                    local = [rotation @ offset for offset in offsets]
                    self.assertAlmostEqual(max(point.x for point in local), surface.size[0] / 2, places=6)
                    self.assertAlmostEqual(max(point.y for point in local), surface.size[1] / 2, places=6)
                    self.assertAlmostEqual(min(point.y for point in local), -.27, places=6)
                    self.assertEqual(surface.contact_capability, 'horizontal_top')
                if description.spec.kind == 'platform':
                    self.assertEqual(surface.contact_capability, 'visual_collision_only')
                    self.assertEqual(surface.anchor_kinds, ())
        self.assertEqual(triangles, 502)
        self.assertLess(max(worst_dimensions, worst_center, worst_top_plane), 1e-6)
        print('OBJECT_GEOMETRY', json.dumps(dict(kinds=8, meshes=21, triangles=triangles,
              worst_local_bound_m=worst_dimensions, worst_world_center_m=worst_center,
              worst_top_plane_m=worst_top_plane)), flush=True)

    def test_cancel_stale_and_partial_failure_preserve_live_scene(self):
        original = spec('chair')
        candidate = self.stage((original,))
        builder.commit_candidate_objects(candidate)
        bpy.context.view_layer.update()
        live = set(self.scene.objects)
        stable_counts = counts()
        base = builder.scene_snapshot(self.scene)
        replacement = replace(original, version=2, material='material.walnut')

        pending = self.update(update=(replacement,))
        self.assertEqual(set(self.scene.objects), live)
        self.assert_code('CONSTRAINT_CONFLICT', self.update, update=(replacement,))
        builder.discard_candidate_objects(pending)
        builder.discard_candidate_objects(pending)
        self.assertEqual(counts(), stable_counts)
        self.assert_code('STALE_REVISION', builder.commit_candidate_objects, pending)

        build_part = builder._build_part
        def partial_failure(collection, item, part):
            if part.part_id.endswith('.back'):
                raise RuntimeError('failure after creating the seat part')
            return build_part(collection, item, part)
        with patch.object(builder, '_build_part', side_effect=partial_failure):
            with self.assertRaisesRegex(RuntimeError, 'after creating'):
                self.update(update=(replacement,))
        self.assertEqual(counts(), stable_counts)

        pending = self.update(update=(replacement,))
        pending._collection[builder._SNAPSHOT] = data.dumps(base)
        self.assert_code('CONSTRAINT_CONFLICT', builder.commit_candidate_objects, pending)
        self.assertEqual(counts(), stable_counts)

        pending = self.update(update=(replacement,))
        publish = builder._publish
        def publication_failure(scene, old, staged):
            publish(scene, old, staged)
            raise RuntimeError('failure after swapping collections')
        with patch.object(builder, '_publish', side_effect=publication_failure):
            with self.assertRaisesRegex(RuntimeError, 'after swapping'):
                builder.commit_candidate_objects(pending)
        self.assertEqual(counts(), stable_counts)
        self.assertEqual(set(self.scene.objects), live)
        self.assertEqual(builder.scene_snapshot(self.scene), base)

        pending = self.update(update=(replacement,))
        live_collection, = self.scene.collection.children
        live_collection[builder._SNAPSHOT] = data.dumps(replace(base, revision=base.revision + 1))
        self.assert_code('STALE_REVISION', builder.commit_candidate_objects, pending)
        self.assertEqual(counts(), stable_counts)
        self.assertEqual(set(self.scene.objects), live)
        self.assertEqual(builder.scene_snapshot(self.scene).revision, base.revision + 1)

    def test_repeated_updates_reuse_resources_and_preserve_unrelated_content(self):
        self.baseline_avatar = bpy.data.objects.new('User-owned marker', None)
        self.scene.collection.objects.link(self.baseline_avatar)
        self.baseline_avatar.location = (1, 2, 3)
        self.baseline_avatar.select_set(True)
        bpy.context.view_layer.objects.active = self.baseline_avatar
        self.addCleanup(bpy.data.objects.remove, self.baseline_avatar, do_unlink=True)
        before = counts()
        stool, table = spec('stool'), spec('table')
        candidate = self.stage((stool, table))
        builder.commit_candidate_objects(candidate)
        stable = counts()
        table_parts = {part: obj.as_pointer() for part, obj in candidate.objects_by_part.items()
                       if part.startswith(table.object_id + '.')}
        mat = next(iter(candidate.objects_by_part.values())).data.materials[0].as_pointer()
        self.assertEqual(tuple(a - b for a, b in zip(stable, before)), (1, 10, 10, 1))
        for i in range(2, 12):
            stool = replace(stool, version=i, dimensions=(.6, .6, .5 + i / 100))
            candidate = self.update(update=(stool,))
            builder.commit_candidate_objects(candidate)
            self.assertEqual(counts(), stable)
            for part, pointer in table_parts.items():
                self.assertEqual(candidate.objects_by_part[part].as_pointer(), pointer)
            self.assertTrue(all(obj.data.materials[0].as_pointer() == mat
                                for obj in candidate.objects_by_part.values()))
        removal = self.update(remove=(data.ObjectVersionRef(stool.object_id, stool.version),
                                      data.ObjectVersionRef(table.object_id, table.version)))
        builder.commit_candidate_objects(removal)
        self.assertEqual(tuple(a - b for a, b in zip(counts(), before)), (1, 0, 0, 0))
        self.assertEqual(set(self.scene.objects), {self.baseline_avatar})
        self.assertEqual(self.baseline_avatar.location, Vector((1, 2, 3)))
        self.assertEqual(bpy.context.view_layer.objects.active, self.baseline_avatar)
        self.assertTrue(self.baseline_avatar.select_get())

    def test_mesh_triangle_and_palette_boundaries(self):
        # The exact 10,000 triangle candidate also exercises all 16 palette keys.
        materials = tuple(builder._PALETTE)
        specs = (tuple(spec('sphere', i, material=materials[i % 16]) for i in range(44))
                 + tuple(spec('cylinder', i) for i in range(2))
                 + tuple(spec('plane', i, size=(1, 1)) for i in range(12)))
        initial = counts()
        self.assert_code('RESOURCE_LIMIT', self.stage, (*specs, spec('plane', 13, size=(1, 1))))
        self.assert_code('RESOURCE_LIMIT', self.stage, tuple(spec('chair', i) for i in range(11)))
        self.assert_code('RESOURCE_LIMIT', self.stage, tuple(
            spec('box', i, material=f'material.paint{i}') for i in range(17)))
        self.assert_code('MISSING_CAPABILITY', self.stage, (spec('box', material='material.unknown'),))
        self.assertEqual(counts(), initial)
        candidate = self.stage(specs)
        builder.commit_candidate_objects(candidate)
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        meshes = [obj.evaluated_get(graph).data for obj in self.scene.objects]
        for mesh in meshes:
            mesh.calc_loop_triangles()
        self.assertEqual(len(meshes), 58)
        self.assertEqual(sum(len(mesh.loop_triangles) for mesh in meshes), 10_000)
        self.assertEqual(len({mesh.materials[0] for mesh in meshes}), 16)
        measured = counts()
        self.assert_code('RESOURCE_LIMIT', self.stage, (spec('plane', 13, size=(1, 1)),))
        self.assertEqual(counts(), measured)
        removal = self.update(remove=tuple(data.ObjectVersionRef(item.object_id, 1) for item in specs))
        builder.commit_candidate_objects(removal)
        limit = self.stage(tuple(spec('box', i) for i in range(64)))
        builder.commit_candidate_objects(limit)
        self.assertEqual(len(self.scene.objects), 64)
        self.assert_code('RESOURCE_LIMIT', self.stage, (spec('box', 64),))
        print('OBJECT_BUDGET meshes=64 triangles=10000 materials=16', flush=True)

    def test_preview_seat_adapter_and_avatar_teardown(self):
        handle = create_demo_avatar()
        try:
            prepare_preview(handle)
            bpy.context.view_layer.update()
            avatar_meshes = {obj: (obj.data, tuple(obj.data.materials), len(obj.data.vertices))
                             for obj in handle.objects if obj.type == 'MESH'}
            floor = handle.environment[0]
            before = counts()
            self.assertEqual(resolve_seat(handle, enabled=False), (Surface(),))
            first = resolve_seat(handle, .45)[1]
            self.assertEqual(first.size, (.60, .45))
            self.assertAlmostEqual(first.height, .45)
            seat_parts = tuple(obj.as_pointer() for obj in handle.environment if obj.get('avatar_seat'))
            self.assertEqual(len(seat_parts), 5)
            self.assertEqual(resolve_seat(handle, .45)[1], first)
            self.assertEqual(tuple(obj.as_pointer() for obj in handle.environment if obj.get('avatar_seat')), seat_parts)
            for height in (.25, .70, .45):
                result = resolve_seat(handle, height)[1]
                self.assertAlmostEqual(result.height, height)
                self.assertEqual(result.center, first.center)
                self.assertEqual(tuple(a - b for a, b in zip(counts(), before)), (1, 5, 5, 1))
            self.assertEqual(resolve_seat(handle, enabled=False), (Surface(),))
            self.assertEqual(handle.environment, [floor])
            self.assertEqual(tuple(a - b for a, b in zip(counts(), before)), (1, 0, 0, 0))
            resolve_seat(handle)
            for obj, record in avatar_meshes.items():
                self.assertEqual((obj.data, tuple(obj.data.materials), len(obj.data.vertices)), record)
        finally:
            bpy.context.window.scene = self.scene
            discard_avatar(handle)
        self.assertFalse(any(mat.get(builder._MATERIAL) == 'material.preview-seat'
                             for mat in bpy.data.materials))

    def test_two_scenes_publish_independently_and_share_palette(self):
        other = bpy.data.scenes.new('Stage 13 second scene')
        try:
            baseline = counts()
            box = spec('box')
            first = self.stage((box,))
            second = builder.build_objects(other, (box,), base_revision=0, transaction_id='second')
            part = f'{box.object_id}.body'
            first_obj = first.objects_by_part[part]
            second_obj = second.objects_by_part[part]
            self.assertNotEqual(first_obj, second_obj)
            self.assertEqual(first_obj.data.materials[0], second_obj.data.materials[0])
            self.assertFalse(self.scene.objects)
            self.assertFalse(other.objects)

            builder.commit_candidate_objects(second)
            builder.discard_candidate_objects(first)
            self.assertFalse(self.scene.objects)
            self.assertEqual(builder.scene_snapshot(self.scene).revision, 0)
            self.assertEqual(tuple(other.objects), (second_obj,))
            self.assertEqual(builder.scene_snapshot(other).revision, 1)
            self.assertEqual(tuple(a - b for a, b in zip(counts(), baseline)), (1, 1, 1, 1))

            replacement = self.stage((box,))
            builder.commit_candidate_objects(replacement)
            part_obj = replacement.objects_by_part[part]
            builder.discard_scene_objects(other)
            self.assertEqual(tuple(self.scene.objects), (part_obj,))
            self.assertEqual(part_obj.data.materials[0].get(builder._MATERIAL), box.material)
            self.assertEqual(tuple(a - b for a, b in zip(counts(), baseline)), (1, 1, 1, 1))
        finally:
            builder.discard_scene_objects(other)
            bpy.data.scenes.remove(other)

    def test_live_transform_edit_invalidates_pending_replacement(self):
        box = spec('box')
        initial = self.stage((box,))
        builder.commit_candidate_objects(initial)
        obj, = self.scene.objects
        location = obj.location.copy()
        resources = counts()
        changed = replace(box, version=2, dimensions=(.8, .6, .6))
        pending = self.update(update=(changed,))
        obj.location.x += .25
        try:
            self.assert_code('STALE_REVISION', builder.commit_candidate_objects, pending)
            self.assertEqual(tuple(self.scene.objects), (obj,))
            self.assertAlmostEqual(obj.location.x, location.x + .25)
            self.assertEqual(counts(), resources)
            self.assertEqual(builder.scene_snapshot(self.scene), initial.snapshot)
        finally:
            obj.location = location
        builder.commit_candidate_objects(self.update(update=(changed,)))
        self.assertEqual(builder.scene_snapshot(self.scene).objects, (changed,))

    def test_one_patch_can_replace_props_at_the_mesh_limit(self):
        boxes = tuple(spec('box', i) for i in range(64))
        initial = self.stage(boxes)
        builder.commit_candidate_objects(initial)
        old_sizes = counts()
        replacement = spec('plane', size=(.8, .9))
        update = replace(boxes[1], version=2, dimensions=(.8, .6, .6))
        stay = initial.objects_by_part[f'{boxes[2].object_id}.body']
        candidate = builder.update_objects(self.scene, data.ScenePatch(
            'at-limit', initial.snapshot.revision, add=(replacement,), update=(update,),
            remove=(data.ObjectVersionRef(boxes[0].object_id, 1),)))
        self.assertEqual(len(self.scene.objects), 64)
        self.assertEqual(builder.scene_snapshot(self.scene), initial.snapshot)
        result = builder.commit_candidate_objects(candidate)
        self.assertEqual(counts(), old_sizes)
        self.assertEqual(len(self.scene.objects), 64)
        self.assertEqual(result.revision, initial.snapshot.revision + 1)
        self.assertEqual(scene_objects := {item.object_id: item for item in result.objects},
                         {item.object_id: item for item in (*boxes[2:], replacement, update)})
        self.assertNotIn(boxes[0].object_id, scene_objects)
        self.assertEqual(candidate.objects_by_part[f'{boxes[2].object_id}.body'], stay)
        self.assertEqual(candidate.objects_by_part[f'{update.object_id}.body'].get('avatar_prop_version'), 2)

    def test_registered_seat_controls_only_change_the_preview_scene(self):
        from avatar_app import main as app

        with patch.dict(app._state, {'avatar': None, 'busy': False}), patch.object(
                app, '_default_avatar', return_value=ROOT / 'absent-demo.fbx'):
            try:
                app.main()
                handle = app._state['avatar']
                self.assertEqual(handle.surfaces, (Surface(),))
                handle.scene.avatar_seat_height = .62
                self.assertEqual(handle.surfaces, (Surface(),))
                handle.scene.avatar_show_seat = True
                self.assertAlmostEqual(handle.surfaces[1].height, .62)
                self.assertEqual(len([obj for obj in handle.environment if obj.get('avatar_seat')]), 5)
                revision = builder.scene_snapshot(handle.scene).revision
                self.scene.avatar_show_seat = True
                self.scene.avatar_seat_height = .31
                self.assertEqual(builder.scene_snapshot(self.scene).revision, 0)
                self.assertEqual(builder.scene_snapshot(handle.scene).revision, revision)
                handle.scene.avatar_seat_height = .31
                self.assertAlmostEqual(handle.surfaces[1].height, .31)
                handle.scene.avatar_show_seat = False
                self.assertEqual(handle.surfaces, (Surface(),))
                self.assertFalse(any(obj.get('avatar_seat') for obj in handle.environment))
            finally:
                if app._state['avatar'] is not None:
                    bpy.context.window.scene = self.scene
                    discard_avatar(app._state['avatar'])
                for name in ('avatar_path', 'avatar_prompt', 'avatar_status', 'avatar_show_seat',
                             'avatar_seat_height', 'avatar_use_reference', 'avatar_reference_url'):
                    if hasattr(bpy.types.Scene, name):
                        delattr(bpy.types.Scene, name)
                for cls in reversed(app.CLASSES):
                    if cls.is_registered:
                        bpy.utils.unregister_class(cls)


if __name__ == '__main__':
    args = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else []
    suite = (unittest.defaultTestLoader.loadTestsFromNames(
        [f'BlenderObjectTests.{name}' for name in args], sys.modules[__name__]) if args else
        unittest.defaultTestLoader.loadTestsFromTestCase(BlenderObjectTests))
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        raise RuntimeError('Stage 13 Blender object checks failed')
