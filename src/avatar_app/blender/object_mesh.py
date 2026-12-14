"""Canonical low-poly geometry shared by the prop builder and collision review."""
import math

from .. import scene_contracts as scene_data


_RING = tuple((math.cos(math.tau * i / scene_data.RADIAL_SEGMENTS),
               math.sin(math.tau * i / scene_data.RADIAL_SEGMENTS))
              for i in range(scene_data.RADIAL_SEGMENTS))


def primitive_geometry(part):
    x, y = (value / 2 for value in part.dimensions[:2])
    square = ((-x, -y), (x, -y), (x, y), (-x, y))
    if part.kind == 'plane':
        return tuple((a, b, 0) for a, b in square), ((0, 1, 2, 3),)
    z = part.dimensions[2] / 2
    if part.kind == 'box':
        vertices = tuple((a, b, h) for h in (-z, z) for a, b in square)
        return vertices, ((3, 2, 1, 0), (4, 5, 6, 7), *_quads(0, 4, 4))
    n = len(_RING)
    if part.kind == 'cylinder':
        vertices = tuple((x * a, y * b, h) for h in (-z, z) for a, b in _RING)
        return vertices, (tuple(reversed(range(n))), tuple(range(n, 2 * n)), *_quads(0, n, n))

    intervals = scene_data.SPHERE_LATITUDE_INTERVALS
    latitudes = tuple(math.pi * (i / intervals - .5) for i in range(1, intervals))
    vertices = [(0, 0, -z)]
    for angle in latitudes:
        vertices.extend((x * math.cos(angle) * a, y * math.cos(angle) * b, z * math.sin(angle))
                        for a, b in _RING)
    north = len(vertices)
    vertices.append((0, 0, z))
    last_ring = north - n
    faces = [(0, 1 + (i + 1) % n, 1 + i) for i in range(n)]
    for start in range(1, last_ring, n):
        faces.extend(_quads(start, start + n, n))
    faces.extend((last_ring + i, last_ring + (i + 1) % n, north) for i in range(n))
    return tuple(vertices), tuple(faces)


def _quads(lower, upper, count):
    return tuple((lower + i, lower + (i + 1) % count, upper + (i + 1) % count, upper + i)
                 for i in range(count))
