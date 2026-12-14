from dataclasses import replace
import json
import math
from pathlib import Path
import unittest

import numpy as np

from avatar_app import scene_contracts as scene
from avatar_app.blender.object_collision import (
    AcquiredSupport, CollisionPolicy, CollisionSample, SkinMesh, prepare_collision_scene,
    review_object_collisions, review_swept_interval,
)
from avatar_app.blender.object_mesh import primitive_geometry
from avatar_app.movement_library import contracts as c
from avatar_app.movement_library.spatial import rotate


FIXTURES = Path(__file__).parent / 'fixtures' / 'object_collision' / 'v1'


def spec(kind='box', *, orientation=scene.IDENTITY, version=1, number=0):
    return scene.ObjectSpec(f'obj.test.{number}', version, kind, (1, 1) if kind == 'plane' else (1, 1, 1),
                            scene.Placement((0, 0, 0), orientation), 'material.default', True,
                            scene.RequestProvenance(('c1',), 'scene_add'))


def skin(points, *, part='arm', time_s=0, contacts=()):
    return CollisionSample(time_s, (
        SkinMesh('mesh', np.asarray(points), np.array(((0, 1, 2),)), (part,), solid=False),), contacts)


def cube(half):
    part = scene.describe_object(replace(spec(), dimensions=(2 * half,) * 3)).visible_parts[0]
    points, faces = primitive_geometry(part)
    triangles = tuple((face[0], face[i], face[i + 1]) for face in faces for i in range(1, len(face) - 1))
    return SkinMesh('torso', np.asarray(points) + (0, 0, .5), np.asarray(triangles))


class CollisionTests(unittest.TestCase):
    def test_published_fixture_matrix(self):
        cases = json.loads((FIXTURES / 'cases.json').read_text(encoding='utf-8'))
        self.assertEqual(cases['schema_version'], 1)
        for row in cases['cases']:
            with self.subTest(case=row['id']):
                prepared = prepare_collision_scene(scene.SceneSnapshot(0, (spec(row['kind']),)))
                if 'outer_half_extent' in row:
                    result = review_object_collisions((CollisionSample(0, (cube(row['outer_half_extent']),)),),
                                                      prepared)
                elif 'delta' in row:
                    first = skin(row['triangle'], part=row['part'])
                    last = skin(np.asarray(row['triangle']) + row['delta'], part=row['part'], time_s=1)
                    self.assertTrue(review_object_collisions((first,), prepared).passed)
                    self.assertTrue(review_object_collisions((last,), prepared).passed)
                    result = review_swept_interval(first, last, prepared, interpolation='linear_vertices')
                    self.assertGreater(result.coverage.refinements, 0)
                else:
                    result = review_object_collisions((skin(row['triangle'], part=row['part']),), prepared)
                self.assertEqual(result.status, 'collision')
                issue, = result.issues
                self.assertEqual(issue.method, row['method'])
                self.assertTrue(issue.proxy_id.endswith('.' + row['proxy'] + '.proxy'))
                self.assertIsNone(issue.penetration_m)

    def test_valid_contact_has_part_region_and_version_scope(self):
        chair = spec('chair')
        prepared = prepare_collision_scene(scene.SceneSnapshot(0, (chair,)))
        top, = scene.describe_object(chair).surfaces
        acquisition = AcquiredSupport('pelvis.patch', top.surface_id, 1, 'pelvis')
        points = ((-.04, 0, .519), (.04, 0, .519), (0, .04, .519))
        first = skin(points, part='pelvis.patch', contacts=(acquisition,))
        second = skin(np.asarray(points) + (.02, 0, 0), part='pelvis.patch', time_s=1, contacts=(acquisition,))
        self.assertTrue(review_object_collisions((first, second), prepared, interpolation='linear_vertices').passed)
        for tested in (
            skin(points, part='arm', contacts=(acquisition,)),
            skin(points, part='pelvis.patch', contacts=(replace(acquisition, object_version=2),)),
            skin(np.asarray(points) - (0, 0, .004), part='pelvis.patch', contacts=(acquisition,)),
            skin(np.asarray(points) - (0, .475, 0), part='pelvis.patch', contacts=(acquisition,)),
        ):
            self.assertEqual(review_object_collisions((tested,), prepared).status, 'collision')

    def test_transformed_near_miss_and_refinement_bounds(self):
        yaw = (math.cos(.4), 0, 0, math.sin(.4))
        box = spec(orientation=yaw)
        prepared = prepare_collision_scene(scene.SceneSnapshot(0, (box,)))
        relative = np.array(((-.48, .501, .4), (.48, .55, .4), (.48, .501, .6)))
        near = np.asarray([rotate(yaw, point) for point in relative])
        first, last = skin(near), skin(near + rotate(yaw, (0, .04, 0)), time_s=1)
        self.assertTrue(review_swept_interval(first, last, prepared, interpolation='linear_vertices').passed)
        self.assertEqual(review_swept_interval(first, last, prepared).issues[0].method, 'uncertified-motion-path')
        start = skin(((-1., 0, .3), (-1., .01, .3), (-1., .01, .4)))
        end = skin(((2., 0, .3), (2., .01, .3), (2., .01, .4)), time_s=1)
        result = review_swept_interval(start, end, prepared, CollisionPolicy(max_refinement=0),
                                       interpolation='linear_vertices')
        self.assertEqual(result.status, 'uncertain')
        self.assertEqual(result.issues[0].method, 'swept-refinement-limit')
        limited = review_swept_interval(start, end, prepared, CollisionPolicy(max_pairs=1),
                                        interpolation='linear_vertices')
        self.assertTrue(limited.resource_limited)
        self.assertEqual(limited.issues[0].method, 'resource-limit')

    def test_shape_versions_validation_and_cancel(self):
        first = prepare_collision_scene(scene.SceneSnapshot(0, (spec(),)))
        updated = prepare_collision_scene(scene.SceneSnapshot(1, (replace(spec(), version=2,
                                                   placement=scene.Placement((2, 0, 0))),)))
        first_again = prepare_collision_scene(first.snapshot)
        self.assertIs(first._shapes[0], first_again._shapes[0])
        self.assertIsNot(first._shapes[0], updated._shapes[0])
        query = skin(((-1, 0, .4), (1, 0, .4), (0, 1, .4)))
        self.assertFalse(review_object_collisions((query,), first).passed)
        self.assertTrue(review_object_collisions((query,), updated).passed)
        with self.assertRaises(ValueError):
            first._shapes[0].bounds[0, 0] = 100
        with self.assertRaises(InterruptedError):
            review_object_collisions((query,), first, cancelled=lambda: True)
        for policy in ({'max_refinement': 5}, {'max_pairs': 2049}, {'contact_tolerance_m': .004}):
            with self.assertRaises(c.MotionContractError):
                CollisionPolicy(**policy)
        with self.assertRaises(c.MotionContractError):
            review_object_collisions((query, query), first)

    def test_all_supported_primitive_meshes_and_open_volume_uncertainty(self):
        for kind in ('box', 'plane', 'sphere', 'cylinder'):
            prepared = prepare_collision_scene(scene.SceneSnapshot(0, (spec(kind),)))
            vertical = skin(((-.1, -.1, -.4), (.1, 0, .6), (0, .1, .6)))
            self.assertEqual(review_object_collisions((vertical,), prepared).status, 'collision', kind)
        outer = cube(2)
        open_mesh = replace(outer, triangles=outer.triangles[:-1])
        prepared = prepare_collision_scene(scene.SceneSnapshot(0, (spec(),)))
        self.assertEqual(review_object_collisions((CollisionSample(0, (open_mesh,)),), prepared).issues[0].method,
                         'containment-unclassified')

    def test_corner_near_miss_can_remain_conservatively_unclassified(self):
        prepared = prepare_collision_scene(scene.SceneSnapshot(0, (spec(),)))
        # All points throughout the motion satisfy x+y >= 1.1 whereas the box
        # reaches only x+y <= 1. The box's individual face planes cannot prove it.
        points = np.array(((.45, .65, .3), (.65, .45, .3), (.7, .7, .6)))
        start = skin(points)
        finish = skin(points + (.01, .01, 0), time_s=1)
        self.assertTrue(review_object_collisions((start,), prepared).passed)
        self.assertTrue(review_object_collisions((finish,), prepared).passed)
        report = review_swept_interval(start, finish, prepared, interpolation='linear_vertices')
        self.assertEqual(report.status, 'uncertain')
        self.assertEqual(report.issues[0].method, 'swept-refinement-limit')
        self.assertFalse(report.resource_limited)


if __name__ == '__main__':
    unittest.main()
