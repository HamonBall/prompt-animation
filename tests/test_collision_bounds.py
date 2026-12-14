import math
import unittest

import numpy as np

from avatar_app.blender.collision_bounds import UncertifiedPath, _Channels, _rotation_speed


class CollisionBoundTests(unittest.TestCase):
    def test_quaternion_bound_covers_interior_peak(self):
        half = math.radians(70) / 2
        first = np.array((math.cos(half), 0, 0, -math.sin(half)))
        last = np.array((math.cos(half), 0, 0, math.sin(half)))
        speed = _rotation_speed(first, last)
        # A normalized line between quaternions peaks at the middle.
        self.assertAlmostEqual(speed, 4 * math.tan(half))
        self.assertGreater(speed, math.radians(140))
        self.assertEqual(_rotation_speed(first, first), 0.)
        with self.assertRaises(UncertifiedPath):
            _rotation_speed(first, -first)

    def test_location_scale_and_rotation_transform_bounds_compose(self):
        parent = _Channels(np.array(((0, 0, 0), (1, 0, 0))), None,
                           np.array(((1, 1, 1), (2, 1, 1)))).bound(0)
        child = _Channels(np.array(((0, 2, 0), (0, 2, 0))), None, np.ones((2, 3))).bound(0)
        combined = parent.compose(child)
        self.assertEqual(combined.linear, 2)
        self.assertEqual(combined.linear_speed, 1)
        self.assertEqual(combined.translation_speed, 3)


if __name__ == '__main__':
    unittest.main()
