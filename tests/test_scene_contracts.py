from dataclasses import replace
import json
import math
from pathlib import Path
import unittest

from avatar_app import scene_contracts as scene
from avatar_app.motion import Surface, validate_action
from avatar_app.movement_library import contracts as c
from avatar_app.movement_library.spatial import inverse, rotate
from avatar_app.movement_library.support import require_surface_point
from avatar_app.planning.action_interpreter import interpret_action, interpret_scene_request
from avatar_app.planning.scene_requests import scene_request_schema


FIXTURES = Path(__file__).parent / 'fixtures' / 'scene_contracts' / 'v1'


def load(record_type, name):
    return scene.loads(record_type, (FIXTURES / name).read_text(encoding='utf-8'))


def prop(kind='box', dimensions=(1, 1, 1), *, number=0, material='material.default'):
    return scene.ObjectSpec(f'obj.test.{number}', 1, kind, dimensions, scene.Placement((0, 0, 0)),
                            material, True, scene.RequestProvenance(('c1',), 'scene_add'))


class SceneContractsTests(unittest.TestCase):
    def assert_code(self, code, function, *args, **kwargs):
        with self.assertRaises(c.MotionContractError) as error:
            function(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def assert_vector(self, actual, expected):
        self.assertEqual(len(actual), len(expected))
        for value, reference in zip(actual, expected):
            self.assertAlmostEqual(value, reference, places=10)

    def test_chair_fixture_and_exact_rotated_support(self):
        snapshot = load(scene.SceneSnapshot, 'chair-scene.json')
        chair, = snapshot.objects
        described = scene.describe_object(chair)
        self.assertEqual(scene.loads(scene.ObjectDescription, scene.dumps(described)), described)
        self.assertEqual(scene.describe_object(chair), described)
        self.assertEqual([part.part_id.rsplit('.', 1)[-1] for part in described.visible_parts],
                         ['seat', 'back', 'front-left', 'front-right', 'rear-left', 'rear-right'])
        self.assertEqual(len(described.collision_proxies), 6)
        for part, proxy in zip(described.visible_parts, described.collision_proxies):
            self.assertEqual((proxy.visible_part_id, proxy.dimensions, proxy.placement),
                             (part.part_id, part.dimensions, part.placement))
            self.assert_vector(proxy.local_max, tuple(v / 2 for v in part.dimensions))
        seat, = described.surfaces
        center, = described.landmarks
        self.assertEqual(center.surface_id, seat.surface_id)
        self.assertEqual(seat.object_version, chair.version)
        self.assertEqual(seat.anchor_kinds, ('pelvis',))
        self.assert_vector(seat.placement.position, (.98, -2, .568))
        self.assert_vector(seat.normal, (0, 0, 1))
        self.assert_vector(seat.size, (.6, .46))
        contact = scene.contact_surface(seat, 'pelvis', name='seat')
        self.assert_vector(contact.size, (.46, .6))
        self.assert_vector(contact.center, (.98, -2))
        self.assertAlmostEqual(contact.height, .568)
        plan, _ = interpret_action('sit on a chair', surfaces=(Surface(), contact))
        self.assertEqual(validate_action(plan).surfaces, (Surface(), contact))
        target = c.ContactAnchor('pelvis.support', 'seat', seat.placement.position, 'world', 'metre')
        self.assertEqual(require_surface_point(target, plan.surfaces), contact)
        outside = replace(target, position=(seat.placement.position[0] + .24, -2, .568))
        self.assert_code('INVALID_PARAMETER', require_surface_point, outside, plan.surfaces)
        self.assert_code('UNRESOLVED_SURFACE', scene.contact_surface, seat, 'palm')

    def test_rotated_adapter_corners_stay_inside_exact_support(self):
        angle = math.radians(35)
        spec = replace(prop(dimensions=(2., .8, .3)),
                       placement=scene.Placement((1, 2, .4), (math.cos(angle / 2), 0, 0, math.sin(angle / 2))))
        top, = scene.describe_object(spec).surfaces
        self.assert_vector(top.placement.position, (1, 2, .7))
        contact = scene.contact_surface(top, 'sole')
        for x in (-contact.size[0] / 2, contact.size[0] / 2):
            for y in (-contact.size[1] / 2, contact.size[1] / 2):
                local = rotate(inverse(top.placement.orientation), (x, y, 0))
                self.assertLessEqual(abs(local[0]), 1. + 1e-12)
                self.assertLessEqual(abs(local[1]), .4 + 1e-12)

    def test_primitives_assemblies_and_capabilities(self):
        cases = (
            ('box', 1, 12, 1., 'rectangle'), ('plane', 1, 2, 0., 'rectangle'),
            ('sphere', 1, 224, None, None), ('cylinder', 1, 60, 1., 'disk'),
            ('chair', 6, 72, .52, 'rectangle'), ('stool', 5, 60, 1., 'rectangle'),
            ('table', 5, 60, 1., 'rectangle'), ('platform', 1, 12, 1., 'rectangle'),
        )
        for kind, count, triangles, height, region in cases:
            with self.subTest(kind=kind):
                spec = prop(kind, (1, 1) if kind == 'plane' else (1, 1, 1))
                desc = scene.describe_object(spec)
                self.assertEqual(len(desc.visible_parts), count)
                self.assertEqual(sum(part.triangles for part in desc.visible_parts), triangles)
                self.assertEqual(scene.scene_budget((spec,)), scene.SceneBudget(count, triangles, 1))
                if height is None:
                    self.assertEqual(desc.surfaces, ())
                    continue
                top, = desc.surfaces
                self.assertAlmostEqual(top.placement.position[2], height)
                self.assertEqual(top.region, region)
                if region == 'disk':
                    self.assert_vector(scene.contact_surface(top, 'sole').size,
                                       (math.cos(math.pi / 16) / math.sqrt(2),) * 2)

    def test_tilted_and_inverted_tops_are_visual_collision_only(self):
        for orientation in ((math.sqrt(.5), math.sqrt(.5), 0, 0), (0, 1, 0, 0)):
            spec = replace(prop(), placement=scene.Placement((0, 0, 0), orientation))
            top, = scene.describe_object(spec).surfaces
            self.assertEqual(top.contact_capability, 'visual_collision_only')
            self.assertEqual(top.anchor_kinds, ())
            self.assert_code('UNRESOLVED_SURFACE', scene.contact_surface, top, 'sole')
            self.assert_code('INVALID_PARAMETER', replace, top, normal=(0, 0, 1))

    def test_schema_and_bad_data(self):
        for field, value, code in (
            ('kind', 'wall', 'INVALID_PARAMETER'), ('dimensions', (1, 1, 0), 'RESOURCE_LIMIT'),
            ('dimensions', (1, 11, 1), 'RESOURCE_LIMIT'), ('dimensions', (1, 1), 'INVALID_PARAMETER'),
            ('dimensions', (float('nan'), 1, 1), 'INVALID_PARAMETER'),
            ('dimensions', (float('inf'), 1, 1), 'INVALID_PARAMETER'),
            ('dimensions', (True, 1, 1), 'INVALID_PARAMETER'),
            ('placement', scene.Placement((15, 15, 0)), 'RESOURCE_LIMIT'),
            ('provenance', None, 'INVALID_PARAMETER'), ('schema_version', 2, 'VERSION_MISMATCH'),
        ):
            with self.subTest(field=field, value=value):
                self.assert_code(code, replace, prop(), **{field: value})
        self.assert_code('INVALID_PARAMETER', scene.Placement, (0, 0, 0), (0, 0, 0, 0))
        self.assert_code('INVALID_PARAMETER', prop, 'plane', (1, 1, .1))
        self.assert_code('INVALID_PARAMETER', prop, 'cylinder', (1, 2, 1))
        self.assert_code('INVALID_PARAMETER', prop, 'sphere', (1, 1, 2))
        at_limit = replace(prop(dimensions=(10, 10, 10)), placement=scene.Placement((12, 16, 0)))
        self.assertEqual(scene.loads(scene.ObjectSpec, scene.dumps(at_limit)), at_limit)
        raw = scene.dumps(at_limit)
        self.assert_code('INVALID_SCHEMA', scene.loads, scene.ObjectSpec,
                         raw.replace('"version":1', '"version":1,"version":1'))
        self.assert_code('INVALID_SCHEMA', scene.loads, scene.ObjectSpec, raw.replace('"version":1', '"version":NaN'))
        self.assert_code('INVALID_SCHEMA', scene.loads, scene.ObjectSpec,
                         json.dumps(dict(json.loads(raw), executable_code='invalid')))
        self.assertIn(':scene:', scene.json_schema(scene.ScenePatch)['$id'])
        self.assertIn('SceneRequestPlan', scene_request_schema()['$defs'])
        described = json.loads(scene.dumps(scene.describe_object(at_limit)))
        described['surfaces'][0]['size'] = [1, 1]
        self.assert_code('INVALID_SCHEMA', scene.loads, scene.ObjectDescription, json.dumps(described))

    def test_transaction_identity_and_ownership(self):
        snapshot = load(scene.SceneSnapshot, 'chair-scene.json')
        patch = load(scene.ScenePatch, 'add-platform.json')
        candidate = scene.apply_scene_patch(snapshot, patch)
        self.assertEqual(candidate.revision, snapshot.revision + 1)
        self.assertEqual(candidate.objects, (*snapshot.objects, *patch.add))
        self.assertEqual(candidate.selected_object_id, snapshot.selected_object_id)
        self.assert_code('STALE_REVISION', scene.apply_scene_patch, candidate, patch)
        self.assert_code('CONSTRAINT_CONFLICT', scene.SceneSnapshot, 0, (prop(), prop()))
        platform, = patch.add
        ref = scene.ObjectVersionRef(platform.object_id, platform.version)
        self.assert_code('CONSTRAINT_CONFLICT', scene.ScenePatch, 'txn', 0, (platform,), (), (ref,))
        self.assert_code('CONSTRAINT_CONFLICT', scene.apply_scene_patch, candidate,
                         replace(patch, base_revision=candidate.revision))
        self.assert_code('UNKNOWN_ID', scene.apply_scene_patch, snapshot,
                         scene.ScenePatch('txn', snapshot.revision, remove=(ref,)))
        user_chair, = snapshot.objects
        self.assert_code('CONSTRAINT_CONFLICT', scene.apply_scene_patch, snapshot,
                         scene.ScenePatch('txn', snapshot.revision, remove=(
                             scene.ObjectVersionRef(user_chair.object_id, user_chair.version),)))
        self.assert_code('VERSION_MISMATCH', scene.apply_scene_patch, candidate,
                         scene.ScenePatch('txn', candidate.revision, update=(platform,)))
        changed = replace(platform, version=2, dimensions=(2, 2, .2))
        updated = scene.apply_scene_patch(candidate, scene.ScenePatch('update', candidate.revision, update=(changed,)))
        self.assertEqual(updated.objects[-1], changed)
        self.assertEqual(scene.describe_object(changed).surfaces[0].object_version, 2)
        self.assertEqual(scene.describe_object(changed).surfaces[0].surface_id,
                         scene.describe_object(platform).surfaces[0].surface_id)
        self.assert_code('VERSION_MISMATCH', scene.apply_scene_patch, updated,
                         scene.ScenePatch('txn', updated.revision, remove=(ref,)))
        removed = scene.apply_scene_patch(replace(updated, selected_object_id=changed.object_id),
                                          scene.ScenePatch('remove', updated.revision,
                                                           remove=(replace(ref, version=2),)))
        self.assertEqual(removed.objects, snapshot.objects)
        self.assertIsNone(removed.selected_object_id)

    def test_patch_counts_whole_expanded_scene_at_budget_edges(self):
        mesh_limit = tuple(prop('chair', number=i) for i in range(10)) + tuple(
            prop(number=i) for i in range(10, 14))
        triangle_limit = (tuple(prop('sphere', number=i) for i in range(44))
                          + tuple(prop('cylinder', number=i) for i in range(44, 46))
                          + tuple(prop('plane', (1, 1), number=i) for i in range(46, 58)))
        material_limit = tuple(prop(number=i, material=f'material.paint{i}') for i in range(16))
        for existing, extra, expected in (
            (mesh_limit, prop(number=64), scene.SceneBudget(64, 768, 1)),
            (triangle_limit, prop('plane', (1, 1), number=64), scene.SceneBudget(58, 10_000, 1)),
            (material_limit, prop(number=64, material='material.another'), scene.SceneBudget(16, 192, 16)),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(scene.scene_budget(existing), expected)
                external = replace(extra, owned_generated=False, provenance=None, object_id='obj.external')
                snapshot = scene.SceneSnapshot(0, (*existing, external))
                patch = scene.ScenePatch('txn', 0, add=(extra,))
                self.assert_code('RESOURCE_LIMIT', scene.apply_scene_patch, snapshot, patch)
                self.assertEqual(scene.scene_budget(snapshot.objects), expected)
        almost_full = scene.SceneSnapshot(3, mesh_limit[:-4])
        self.assert_code('RESOURCE_LIMIT', scene.apply_scene_patch, almost_full,
                         scene.ScenePatch('chair', 3, add=(prop('chair', number=64),)))

    def test_requests_create_once_reuse_and_preserve_unsupported_intent(self):
        empty = scene.SceneSnapshot(0)
        planned = interpret_scene_request('Sit on a chair, and then sit on a chair.', empty, 'sit')
        chair, = planned.patch.add
        self.assertEqual(chair.kind, 'chair')
        self.assertEqual(chair.provenance, scene.RequestProvenance(('c1',), 'interaction'))
        self.assertEqual(len(planned.bindings), 2)
        self.assertEqual(planned.bindings[0].object_ref, planned.bindings[1].object_ref)
        self.assertEqual(interpret_scene_request('Sit on a chair, and then sit on a chair.', empty, 'sit'), planned)
        self.assertEqual(empty.objects, ())
        snapshot = load(scene.SceneSnapshot, 'chair-scene.json')
        for prompt in ('use this chair', 'sit on a chair', 'Use chair obj.studio-chair.'):
            with self.subTest(prompt=prompt):
                result = interpret_scene_request(prompt, snapshot, 'reuse')
                self.assertEqual(result.patch.add, ())
                binding, = result.bindings
                self.assertEqual(binding.status, 'existing')
                self.assertEqual(binding.object_ref.object_id, snapshot.selected_object_id)
        unsupported = interpret_scene_request('add a simple room', empty, 'room')
        self.assertEqual(unsupported.requests[0].intent, 'scene_add')
        self.assertEqual(unsupported.requests[0].clause, 'add a simple room')
        self.assertEqual(unsupported.bindings[0].status, 'unsupported')
        self.assertEqual(unsupported.patch.add, ())
        self.assertEqual(interpret_scene_request('Create a stool.', empty, 'add').patch.add[0].kind, 'stool')
        for prompt in ('fly like a fish', 'fly as if you were a chair', 'do not add a chair'):
            result = interpret_scene_request(prompt, empty, 'motion')
            self.assertEqual((result.requests, result.patch.add), ((), ()))

    def test_missing_ambiguous_invalid_and_tilted_references(self):
        snapshot = load(scene.SceneSnapshot, 'chair-scene.json')
        self.assert_code('UNKNOWN_ID', interpret_scene_request, 'use this chair', scene.SceneSnapshot(0), 'missing')
        self.assert_code('UNKNOWN_ID', interpret_scene_request, 'use chair obj.missing', snapshot, 'missing')
        ambiguous = replace(snapshot, objects=(*snapshot.objects, prop('chair')))
        self.assert_code('CONSTRAINT_CONFLICT', interpret_scene_request, 'sit on a chair', ambiguous, 'ambiguous')
        chair, = snapshot.objects
        tilted = replace(chair, placement=scene.Placement((0, 0, 0), (0, 1, 0, 0)))
        self.assert_code('UNRESOLVED_SURFACE', interpret_scene_request, 'use this chair',
                         replace(snapshot, objects=(tilted,)), 'tilted')

    def test_table_hand_binding_preserves_side_identity_and_version(self):
        table = replace(prop('table'), version=3)
        snapshot = scene.SceneSnapshot(4, (table,), table.object_id)
        plan = interpret_scene_request('Put my left hand on this table while looking right', snapshot, 'palm')
        request, = plan.requests
        binding, = plan.bindings
        self.assertEqual((request.hand_side, request.support_anchor), ('left', 'palm'))
        self.assertEqual(binding.object_ref, scene.ObjectVersionRef(table.object_id, 3))
        self.assertEqual(binding.surface_id, scene.describe_object(table).surfaces[0].surface_id)
        self.assertEqual(plan.patch.add, ())
        self.assert_code('UNKNOWN_ID', interpret_scene_request, 'Place a hand on the table',
                         scene.SceneSnapshot(0), 'missing-table')


if __name__ == '__main__':
    unittest.main()
