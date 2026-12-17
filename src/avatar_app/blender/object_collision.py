"""Conservative collision review against the exact convex Stage 13 meshes."""
from dataclasses import dataclass, field, replace
from functools import lru_cache
import math

import numpy as np

from ..movement_library import contracts as c
from ..movement_library.spatial import rotate
from ..scene_contracts import CollisionIssue, SceneSnapshot, describe_object
from .object_mesh import primitive_geometry


_EPS = 1e-8
_MAX_MESHES = 64
_MAX_VERTICES = 250_000
_MAX_FACES = 500_000


@dataclass(frozen=True)
class CollisionPolicy(c.Record):
    contact_tolerance_m: c.Number = .003
    max_refinement: int = 4
    max_pairs: int = 2048

    def _validate(self):
        if not (0 <= self.contact_tolerance_m <= .003 and 0 <= self.max_refinement <= 4
                and 1 <= self.max_pairs <= 2048):
            c.fail('INVALID_PARAMETER', 'Collision policy exceeds the reviewed tolerance or work envelope')


@dataclass(frozen=True)
class AcquiredSupport(c.Record):
    part: c.ID
    surface_id: c.ID
    object_version: int
    anchor: c.ID

    def _validate(self):
        if self.object_version < 1:
            c.fail('INVALID_PARAMETER', 'Acquired support requires an object version')


def _immutable(array):
    array = np.ascontiguousarray(array)
    return np.frombuffer(array.tobytes(), dtype=array.dtype).reshape(array.shape)


@lru_cache(maxsize=16)
def _closed_topology(encoded):
    triangles = np.frombuffer(encoded, dtype=np.int64).reshape(-1, 3)
    edges = np.concatenate((triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]))
    undirected, counts = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
    return bool(len(undirected) and np.all(counts == 2))


@dataclass(frozen=True, eq=False)
class SkinMesh:
    mesh_id: str
    vertices: np.ndarray
    triangles: np.ndarray
    parts: tuple[str, ...] = ()
    solid: bool = True
    polygon_parts: tuple[str, ...] = ()
    _groups: tuple = field(init=False, repr=False)

    def __post_init__(self):
        c.check_type(self.mesh_id, c.ID, 'skin.mesh_id')
        vertices, triangles = np.asarray(self.vertices), np.asarray(self.triangles)
        if (vertices.ndim != 2 or vertices.shape[1:] != (3,) or not len(vertices)
                or triangles.ndim != 2 or triangles.shape[1:] != (3,) or not len(triangles)
                or vertices.dtype.kind not in 'fiu' or triangles.dtype.kind not in 'iu'):
            c.fail('INVALID_PARAMETER', 'Evaluated skin needs numeric XYZ coordinates and triangle indices')
        if len(vertices) > _MAX_VERTICES or len(triangles) > _MAX_FACES:
            c.fail('RESOURCE_LIMIT', 'Evaluated skin exceeds the collision mesh budget')
        if (not np.isfinite(vertices).all() or triangles.min() < 0 or triangles.max() >= len(vertices)
                or np.any(triangles == np.roll(triangles, 1, axis=1))):
            c.fail('INVALID_PARAMETER', 'Evaluated skin contains nonfinite geometry or malformed triangles')
        c.check_type(self.solid, bool, 'skin.solid')
        if type(self.parts) is not tuple or self.parts and len(self.parts) != len(triangles):
            c.fail('INVALID_PARAMETER', 'Part labels must correspond one-to-one with skin triangles')
        labels = {}
        if self.parts:
            for index, name in enumerate(self.parts):
                labels.setdefault(name, []).append(index)
        else:
            labels['body'] = np.arange(len(triangles))
        if len(labels) > 64:
            c.fail('RESOURCE_LIMIT', 'Evaluated skin exceeds its part budget')
        for label in labels:
            c.check_type(label, c.ID, 'skin.part')
        object.__setattr__(self, 'vertices', _immutable(vertices.astype(np.float64, copy=False)))
        object.__setattr__(self, 'triangles', _immutable(triangles.astype(np.int64, copy=False)))
        object.__setattr__(self, '_groups', tuple((name, _immutable(np.asarray(indices)))
                                                  for name, indices in labels.items()))


@dataclass(frozen=True)
class CollisionSample:
    time_s: float
    meshes: tuple[SkinMesh, ...]
    contacts: tuple[AcquiredSupport, ...] = ()

    def __post_init__(self):
        if (type(self.time_s) not in (int, float) or not 0 <= self.time_s <= c.MAX_SECONDS
                or type(self.meshes) is not tuple or not self.meshes
                or type(self.contacts) is not tuple or len(self.contacts) > c.MAX_CONTACTS
                or any(type(mesh) is not SkinMesh for mesh in self.meshes)
                or any(type(contact) is not AcquiredSupport for contact in self.contacts)):
            c.fail('INVALID_PARAMETER', 'Invalid evaluated collision sample')
        if (len(self.meshes) > _MAX_MESHES or sum(len(mesh.triangles) for mesh in self.meshes) > _MAX_FACES
                or sum(len(mesh.vertices) for mesh in self.meshes) > _MAX_VERTICES):
            c.fail('RESOURCE_LIMIT', 'Evaluated collision sample exceeds its mesh budget')
        c.distinct(self.meshes, 'mesh_id')


@dataclass(frozen=True)
class Coverage:
    samples: int = 0
    intervals: int = 0
    pairs: int = 0
    refinements: int = 0


@dataclass(frozen=True)
class CollisionReport:
    issues: tuple[CollisionIssue, ...]
    coverage: Coverage
    issue_count: int
    resource_limited: bool = False

    @property
    def passed(self):
        return self.issue_count == 0 and not self.resource_limited

    @property
    def status(self):
        if any(issue.classification == 'definite' for issue in self.issues):
            return 'collision'
        return 'clear' if self.passed else 'uncertain'


@dataclass(frozen=True, eq=False)
class _Shape:
    proxy: object
    bounds: np.ndarray
    center: np.ndarray
    normals: np.ndarray
    offsets: np.ndarray
    surface: object
    support_axes: np.ndarray | None = None
    support_bounds: np.ndarray | None = None


@dataclass(frozen=True)
class CollisionScene:
    snapshot: SceneSnapshot
    _shapes: tuple[_Shape, ...]


@lru_cache(maxsize=128)
def _prepare_shape(proxy, part, surface):
    vertices, faces = primitive_geometry(part)
    if part.kind == 'plane':
        normals = np.array(((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)))
        x, y = proxy.local_max[:2]
        offsets = np.array((x, x, y, y, 0, 0))
    else:
        points = np.asarray(vertices)
        triangles = points[np.asarray([face[:3] for face in faces])]
        normals = np.cross(triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0])
        lengths = np.linalg.norm(normals, axis=1)
        if not np.all(np.isfinite(lengths) & (lengths > 0)):
            c.fail('MISSING_CAPABILITY', 'Prop mesh has a degenerate collision face')
        normals /= lengths[:, None]
        offsets = np.einsum('ij,ij->i', normals, triangles[:, 0])
    orientation = part.placement.orientation
    center = np.asarray(part.placement.position)
    world_vertices = np.asarray([rotate(orientation, point) for point in vertices]) + center
    normals = np.asarray([rotate(orientation, normal) for normal in normals])
    support_axes = support_bounds = None
    if surface is not None:
        support_axes = _immutable([rotate(surface.placement.orientation, axis)
                                  for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))])
        local = (world_vertices - surface.placement.position) @ support_axes.T
        support_bounds = _immutable((local.min(axis=0), local.max(axis=0)))
    return _Shape(proxy, _immutable((world_vertices.min(axis=0), world_vertices.max(axis=0))),
                  _immutable(center), _immutable(normals), _immutable(offsets + normals @ center), surface,
                  support_axes, support_bounds)


def prepare_collision_scene(scene_snapshot):
    """Prepare immutable data from a validated, static Stage 13 snapshot."""
    if type(scene_snapshot) is not SceneSnapshot:
        c.fail('INVALID_PARAMETER', 'Collision review requires a versioned scene snapshot')
    shapes = []
    for spec in scene_snapshot.objects:
        if not spec.owned_generated:
            c.fail('MISSING_CAPABILITY', 'External props have no verified collision geometry')
        description = describe_object(spec)
        surfaces = {surface.visible_part_id: surface for surface in description.surfaces}
        shapes.extend(_prepare_shape(proxy, part, surfaces.get(part.part_id))
                      for proxy, part in zip(description.collision_proxies, description.visible_parts, strict=True))
    return CollisionScene(scene_snapshot, tuple(shapes))


def _issue(shape, interval, part, method, *, definite=False):
    proxy = shape.proxy
    return CollisionIssue(interval, part, proxy.object_id, proxy.object_version, proxy.proxy_id,
                          'intersection' if definite else 'collision_uncertain', method,
                          'definite' if definite else 'conservative')


def _near(points, bounds):
    return np.all(points.max(axis=-2) >= bounds[0] - _EPS, axis=-1) & np.all(
        points.min(axis=-2) <= bounds[1] + _EPS, axis=-1)


def _support_match(shape, part, contacts):
    surface = shape.surface
    return (surface is not None and surface.contact_capability == 'horizontal_top'
            and any(contact.part == part and contact.surface_id == surface.surface_id
                    and contact.object_version == surface.object_version
                    and contact.anchor in surface.anchor_kinds for contact in contacts))


def _allow(points, shape, part, contacts, policy, padding=None):
    if not _support_match(shape, part, contacts):
        return False
    surface = shape.surface
    # A caller labels only the actual acquired skin patch with this part ID.
    # Everything else, even skin on the same anatomical limb, remains checked.
    local = (points - surface.placement.position) @ shape.support_axes.T
    pad = 0. if padding is None else padding
    minimum = (_swept_support_height(local, shape.support_bounds, pad) if padding is not None
               else float(local[:, 2].min()))
    if minimum < -policy.contact_tolerance_m - _EPS:
        return False
    if surface.region == 'disk':
        return bool(np.all(np.linalg.norm(local[:, :2], axis=1) + pad <= surface.size[0] / 2 + _EPS))
    half_size = np.asarray(surface.size) / 2
    if padding is None:
        return bool(np.all(np.abs(local[:, :2]) <= half_size + _EPS))
    # Only the intersection with the prop can touch it. Bound that intersection
    # in the support frame, retaining the exclusion behind a chair's seat.
    low = np.maximum((local[:, :2] - pad[:, None]).min(axis=0), shape.support_bounds[0, :2])
    high = np.minimum((local[:, :2] + pad[:, None]).max(axis=0), shape.support_bounds[1, :2])
    return bool(np.all(low >= -half_size - _EPS) and np.all(high <= half_size + _EPS))


def _swept_support_height(points, bounds, padding):
    """Lower bound on swept height over the prop's horizontal footprint."""
    pad = float(np.max(padding))
    minimum = float(points[:, 2].min()) - pad
    for axis in (0, 1):
        x, z = points[:, axis], points[:, 2]
        low, high = bounds[0, axis] - pad, bounds[1, axis] + pad
        inside = (x >= low) & (x <= high)
        height = float(z[inside].min(initial=np.inf))
        # A convex hull clipped by this strip can attain its lowest point
        # at a vertex or where a hull edge meets one of the two limits.
        for edge in (low, high):
            left, right = np.flatnonzero(x < edge), np.flatnonzero(x > edge)
            if len(left) and len(right):
                a, b = np.ix_(left, right)
                u = (edge - x[a]) / (x[b] - x[a])
                height = min(height, float((z[a] + u * (z[b] - z[a])).min()))
        minimum = max(minimum, height - pad)
    return minimum


def _clip(triangle, shape):
    """Clip the entire skin triangle, including crossings with all vertices outside."""
    return clip_half_spaces(triangle, shape.normals, shape.offsets)


def clip_half_spaces(triangle, normals, offsets):
    polygon = list(triangle)
    for normal, offset in zip(normals, offsets, strict=True):
        previous = polygon[-1]
        d_prev = previous @ normal - offset
        clipped = []
        for point in polygon:
            distance = point @ normal - offset
            if (distance <= _EPS) != (d_prev <= _EPS):
                fraction = (d_prev - _EPS) / (d_prev - distance)
                clipped.append(previous + fraction * (point - previous))
            if distance <= _EPS:
                clipped.append(point)
            previous, d_prev = point, distance
        if not clipped:
            return None
        polygon = clipped
    return np.asarray(polygon)


def _ray_parity(origin, triangles, direction):
    p0, p1, p2 = triangles.transpose(1, 0, 2)
    a, b = p1 - p0, p2 - p0
    cross = np.cross(direction, b)
    determinant = np.einsum('ij,ij->i', a, cross)
    active = np.abs(determinant) > _EPS**2
    displacement = origin - p0[active]
    determinant, cross = determinant[active], cross[active]
    u = np.einsum('ij,ij->i', displacement, cross) / determinant
    q = np.cross(displacement, a[active])
    v = (q @ direction) / determinant
    distance = np.einsum('ij,ij->i', b[active], q) / determinant
    hits = (distance >= -_EPS) & (u >= -_EPS) & (v >= -_EPS) & (u + v <= 1 + _EPS)
    if np.any(hits & ((distance <= _EPS) | (u <= _EPS) | (v <= _EPS) | (u + v >= 1 - _EPS))):
        return None
    return bool(np.count_nonzero(hits) % 2)


def _contains_center(mesh, triangles, center):
    if not mesh.solid or not np.all(_near(triangles.reshape(-1, 3), (center, center))):
        return False
    if not _closed_topology(mesh.triangles.tobytes()):
        # A complete line that misses the skin cannot lie inside any volume
        # enclosed by that skin. Prove the miss with triangle projections.
        low, high = triangles.min(axis=1), triangles.max(axis=1)
        near = (low <= center + _EPS) & (high >= center - _EPS)
        if any(not np.any(near[:, a] & near[:, b]) for a, b in ((0, 1), (0, 2), (1, 2))):
            return False
        return None
    directions = ((1., .173, .387), (-.316, 1., .158), (.221, -.419, 1.))
    results = {_ray_parity(center, triangles, np.asarray(direction)) for direction in directions} - {None}
    return results.pop() if len(results) == 1 else None


def _charge(work, policy):
    if work[0] == policy.max_pairs:
        return False
    work[0] += 1
    return True


def _static(sample, scene, policy, work):
    interval = (sample.time_s, sample.time_s)
    uncertainty = None
    for mesh in sample.meshes:
        triangles = mesh.vertices[mesh.triangles]
        for shape in scene._shapes:
            if not _near(triangles.reshape(-1, 3), shape.bounds):
                continue
            near = _near(triangles, shape.bounds)
            for part, indices in mesh._groups:
                relevant = indices[near[indices]]
                if not len(relevant):
                    continue
                if not _charge(work, policy):
                    return _issue(shape, interval, part, 'resource-limit')
                for index in relevant:
                    clipped = _clip(triangles[index], shape)
                    if clipped is not None and not _allow(clipped, shape, part, sample.contacts, policy):
                        return _issue(shape, interval, part, 'triangle-clip', definite=True)
            if mesh.solid and np.all(_near(triangles.reshape(-1, 3), (shape.center, shape.center))):
                if not _charge(work, policy):
                    return _issue(shape, interval, mesh.mesh_id, 'resource-limit')
                contained = _contains_center(mesh, triangles, shape.center)
                if contained:
                    return _issue(shape, interval, mesh.mesh_id, 'closed-mesh-containment', definite=True)
                if contained is None:
                    uncertainty = _issue(shape, interval, mesh.mesh_id, 'containment-unclassified')
    return uncertainty


def _same_topology(previous, current):
    return len(previous.meshes) == len(current.meshes) and all(
        a.mesh_id == b.mesh_id and a.solid == b.solid and a.parts == b.parts
        and a.vertices.shape == b.vertices.shape and np.array_equal(a.triangles, b.triangles)
        for a, b in zip(previous.meshes, current.meshes))


def _sweep_flags(previous, current, scene, policy, work):
    common = tuple(contact for contact in previous.contacts if contact in current.contacts)
    interval = (previous.time_s, current.time_s)
    flag = None
    for left, right in zip(previous.meshes, current.meshes):
        starts, ends = left.vertices[left.triangles], right.vertices[right.triangles]
        low = np.minimum(starts.min(axis=1), ends.min(axis=1))
        high = np.maximum(starts.max(axis=1), ends.max(axis=1))
        for shape in scene._shapes:
            near = np.all(high >= shape.bounds[0] - _EPS, axis=1) & np.all(low <= shape.bounds[1] + _EPS, axis=1)
            for part, indices in left._groups:
                relevant = indices[near[indices]]
                if not len(relevant):
                    continue
                if not _charge(work, policy):
                    return _issue(shape, interval, part, 'resource-limit')
                for index in relevant:
                    hull = np.concatenate((starts[index], ends[index]))
                    if np.any(np.all(hull @ shape.normals.T > shape.offsets + _EPS, axis=0)):
                        continue
                    if not _allow(hull, shape, part, common, policy):
                        flag = _issue(shape, interval, part, 'swept-refinement-limit')
                        break
    return flag


def _bisect(previous, current, scene, policy, work, depth=0):
    flag = _sweep_flags(previous, current, scene, policy, work)
    if flag is None or flag.method == 'resource-limit' or depth == policy.max_refinement:
        return flag
    work[1] += 1
    midpoint = CollisionSample(
        (previous.time_s + current.time_s) / 2,
        tuple(replace(a, vertices=(a.vertices + b.vertices) / 2)
              for a, b in zip(previous.meshes, current.meshes)),
        tuple(contact for contact in previous.contacts if contact in current.contacts))
    found = _static(midpoint, scene, policy, work)
    if found is not None:
        return found
    first = _bisect(previous, midpoint, scene, policy, work, depth + 1)
    if first is not None and (first.classification == 'definite' or first.method == 'resource-limit'):
        return first
    second = _bisect(midpoint, current, scene, policy, work, depth + 1)
    if second is not None and (second.classification == 'definite' or second.method == 'resource-limit'):
        return second
    return first or second


def _interval(previous, current, scene, policy, work, interpolation):
    if current.time_s <= previous.time_s:
        c.fail('INVALID_PARAMETER', 'Collision sample times must strictly increase')
    if not scene._shapes:
        return None
    if interpolation != 'linear_vertices' or not _same_topology(previous, current):
        return _issue(scene._shapes[0], (previous.time_s, current.time_s), 'body', 'uncertified-motion-path')
    return _bisect(previous, current, scene, policy, work)


def review_swept_interval(previous_sample, current_sample, collision_scene, policy=CollisionPolicy(), *,
                          interpolation='sampled'):
    """Classify both endpoints and the intervening movement under one pair budget."""
    if interpolation not in ('sampled', 'linear_vertices'):
        c.fail('INVALID_PARAMETER', 'Unsupported collision interpolation mode')
    work = [0, 0]
    if current_sample.time_s <= previous_sample.time_s:
        c.fail('INVALID_PARAMETER', 'Collision sample times must strictly increase')
    checked = 1
    interval_checked = False
    issue = _static(previous_sample, collision_scene, policy, work)
    if issue is None:
        checked += 1
        issue = _static(current_sample, collision_scene, policy, work)
    if issue is None:
        interval_checked = True
        issue = _interval(previous_sample, current_sample, collision_scene, policy, work, interpolation)
    return CollisionReport((issue,) if issue else (), Coverage(checked, int(interval_checked), *work),
                           int(issue is not None),
                           bool(issue and issue.method == 'resource-limit'))


def review_object_collisions(evaluated_motion, collision_scene, policy=CollisionPolicy(), *,
                             interpolation='sampled', cancelled=lambda: False):
    """Review a stream of samples, retaining bounded diagnostic records."""
    if interpolation not in ('sampled', 'linear_vertices'):
        c.fail('INVALID_PARAMETER', 'Unsupported collision interpolation mode')
    return _review_samples(
        evaluated_motion, collision_scene, policy, cancelled,
        lambda previous, current, work, _: _interval(
            previous, current, collision_scene, policy, work, interpolation))


def _review_samples(evaluated_motion, collision_scene, policy, cancelled, interval_review):
    review = _review_sample_frames(evaluated_motion, collision_scene, policy, cancelled, interval_review)
    try:
        while True:
            next(review)
    except StopIteration as completed:
        return completed.value


def _review_sample_frames(evaluated_motion, collision_scene, policy, cancelled, interval_review):
    previous = None
    issues = []
    count = intervals = issue_count = pairs = refinements = 0
    limited = False
    for sample in evaluated_motion:
        if cancelled():
            raise InterruptedError('Object collision review cancelled')
        if type(sample) is not CollisionSample:
            c.fail('INVALID_PARAMETER', 'Collision sample is missing evaluated geometry')
        count += 1
        if count > c.MAX_SAMPLES:
            c.fail('RESOURCE_LIMIT', 'Collision timeline exceeds its sample budget')
        work = [0, 0]
        found = [_static(sample, collision_scene, policy, work)]
        if previous is not None:
            intervals += 1
            swept_work = [0, 0]
            found.append(interval_review(previous, sample, swept_work, intervals - 1))
            pairs += swept_work[0]
            refinements += swept_work[1]
        previous = sample
        pairs += work[0]
        for issue in (item for item in found if item is not None):
            limited |= issue.method == 'resource-limit'
            issue_count += 1
            if len(issues) < 128:
                issues.append(issue)
            elif issue.classification == 'definite' and issues[-1].classification != 'definite':
                issues[-1] = issue
        yield count
    if not count:
        c.fail('INVALID_PARAMETER', 'Collision review needs at least one evaluated pose')
    return CollisionReport(tuple(issues), Coverage(count, intervals, pairs, refinements), issue_count, limited)


def _bounded_flags(previous, current, bounds, span, scene, policy, work):
    interval = previous.time_s, current.time_s
    common = tuple(contact for contact in previous.contacts if contact in current.contacts)
    flags = None
    if len(previous.meshes) != len(bounds) or len(current.meshes) != len(bounds):
        return _issue(scene._shapes[0], interval, 'body', 'uncertified-motion-path')
    for left, right, bound in zip(previous.meshes, current.meshes, bounds, strict=True):
        if (left.mesh_id != bound.mesh_id or right.mesh_id != bound.mesh_id
                or len(left.vertices) != len(bound.speeds) or len(right.vertices) != len(bound.speeds)):
            return _issue(scene._shapes[0], interval, bound.mesh_id, 'uncertified-motion-path')
        pad = bound.padding(span)
        low = np.minimum(left.vertices, right.vertices) - pad[:, None]
        high = np.maximum(left.vertices, right.vertices) + pad[:, None]
        mesh_low, mesh_high = low.min(axis=0), high.max(axis=0)
        candidates = tuple(shape for shape in scene._shapes if np.all(mesh_high >= shape.bounds[0] - _EPS)
                           and np.all(mesh_low <= shape.bounds[1] + _EPS))
        if not candidates:
            continue
        faces = bound.faces
        face_low, face_high = low[faces].min(axis=1), high[faces].max(axis=1)
        for shape in candidates:
            nearby = np.flatnonzero(np.all(face_high >= shape.bounds[0] - _EPS, axis=1)
                                    & np.all(face_low <= shape.bounds[1] + _EPS, axis=1))
            if not len(nearby):
                continue
            if not _charge(work, policy):
                return _issue(shape, interval, bound.mesh_id, 'resource-limit')
            labelled = len(left.polygon_parts) == len(faces) and left.polygon_parts == right.polygon_parts
            for index in nearby:
                # Project the two endpoint hulls and outward vertex balls.
                # One separating plane suffices to exclude this face's sweep.
                vertices = faces[index]
                planes = shape.normals.T
                if np.any(np.all(np.minimum(left.vertices[vertices] @ planes, right.vertices[vertices] @ planes)
                                 - pad[vertices, None] > shape.offsets + _EPS, axis=0)):
                    continue
                points = np.concatenate((left.vertices[vertices], right.vertices[vertices]))
                radii = np.tile(pad[vertices], 2)
                if shape.support_bounds is not None:
                    local = (points - shape.surface.placement.position) @ shape.support_axes.T
                    if _swept_support_height(local, shape.support_bounds, radii) > shape.support_bounds[1, 2] + _EPS:
                        continue
                if labelled and _allow(
                    points, shape, left.polygon_parts[index], common, policy, radii):
                    continue
                flags = _issue(shape, interval, bound.mesh_id, 'swept-refinement-limit')
                break
    return flags


def _bisect_blender(previous, current, first_frame, last_frame, bounds, scene, policy, work, sample, depth=0):
    flag = _bounded_flags(previous, current, bounds, last_frame - first_frame, scene, policy, work)
    if flag is None or flag.method != 'swept-refinement-limit' or depth == policy.max_refinement:
        return flag
    work[1] += 1
    middle_frame = (first_frame + last_frame) / 2
    # Common acquired support also applies at subframes of the same hold.
    contacts = tuple(contact for contact in previous.contacts if contact in current.contacts)
    middle = sample(middle_frame, contacts)
    found = _static(middle, scene, policy, work)
    if found is not None and (found.classification == 'definite' or found.method == 'resource-limit'):
        return found
    first = _bisect_blender(previous, middle, first_frame, middle_frame, bounds, scene, policy, work,
                            sample, depth + 1)
    if first is not None and (first.classification == 'definite' or first.method == 'resource-limit'):
        return first
    second = _bisect_blender(middle, current, middle_frame, last_frame, bounds, scene, policy, work,
                             sample, depth + 1)
    if second is not None and (second.classification == 'definite' or second.method == 'resource-limit'):
        return second
    return found or first or second


def capture_blender_sample(handle, time_s, *, contacts=(), part_labels=None):
    """Read evaluated world-space skin; release Blender's temporary meshes promptly."""
    import bpy

    graph = bpy.context.evaluated_depsgraph_get()
    meshes = []
    for index, obj in enumerate(handle.objects):
        if obj.type != 'MESH':
            continue
        evaluated = obj.evaluated_get(graph)
        mesh = evaluated.to_mesh()
        try:
            if len(mesh.vertices) > _MAX_VERTICES or len(mesh.polygons) > _MAX_FACES:
                c.fail('RESOURCE_LIMIT', 'Evaluated Blender skin exceeds the collision mesh budget')
            mesh.calc_loop_triangles()
            if not mesh.loop_triangles:
                continue
            if len(mesh.loop_triangles) > _MAX_FACES:
                c.fail('RESOURCE_LIMIT', 'Evaluated Blender skin exceeds the triangle budget')
            vertices = np.empty(len(mesh.vertices) * 3, np.float32)
            mesh.vertices.foreach_get('co', vertices)
            matrix = np.asarray(evaluated.matrix_world, dtype=np.float64)
            world = vertices.reshape(-1, 3) @ matrix[:3, :3].T + matrix[:3, 3]
            triangles = np.empty(len(mesh.loop_triangles) * 3, np.int32)
            mesh.loop_triangles.foreach_get('vertices', triangles)
            triangles = triangles.reshape(-1, 3)
            labels = part_labels(obj, mesh) if part_labels else ()
            polygon_parts = ()
            if labels and len(labels) == len(mesh.loop_triangles):
                by_polygon = [None] * len(mesh.polygons)
                for triangle, label in zip(mesh.loop_triangles, labels, strict=True):
                    i = triangle.polygon_index
                    if by_polygon[i] is None:
                        by_polygon[i] = label
                    elif by_polygon[i] != label:
                        by_polygon[i] = 'body'
                polygon_parts = tuple(part or 'body' for part in by_polygon)
            meshes.append(SkinMesh(f'avatar.mesh.{index}', world, triangles, labels,
                                   polygon_parts=polygon_parts))
        finally:
            evaluated.to_mesh_clear()
    return CollisionSample(time_s, tuple(meshes), contacts)


@dataclass(frozen=True)
class BlenderCollisionReview:
    collision_scene: CollisionScene
    policy: CollisionPolicy = CollisionPolicy()
    candidate: object = None
    part_labels: object = None
    contacts_at: object = None
    cancelled: object = lambda: False
    publish_candidate: bool = False
    measured_contact: tuple[str, str, AcquiredSupport] | None = None

    def contacts_for(self, snapshot):
        anchor, surface, contact = self.measured_contact
        if anchor in snapshot.active_contacts and any(
                item.anchor_id == anchor and item.surface_id == surface for item in snapshot.contact_anchors):
            return (contact,)
        return ()

    def publish(self, scene):
        from .objects import commit_candidate_objects, verify_collision_snapshot

        if self.cancelled():
            raise InterruptedError('Object interaction cancelled')
        verify_collision_snapshot(scene, self.collision_scene.snapshot, self.candidate)
        if self.candidate is not None:
            commit_candidate_objects(self.candidate)

    def __call__(self, handle, count, fps):
        review = self.frames(handle, count, fps)
        try:
            while True:
                next(review)
        except StopIteration as completed:
            return completed.value

    def frames(self, handle, count, fps, *, baked_supports=None):
        from .collision_bounds import BlenderSweepBounds, UncertifiedPath
        from .objects import verify_collision_snapshot

        scene = handle.scene
        verify_collision_snapshot(scene, self.collision_scene.snapshot, self.candidate)
        frame, subframe = scene.frame_current, scene.frame_subframe

        def capture_at(position, contacts):
            if self.cancelled():
                raise InterruptedError('Object collision review cancelled')
            integer = int(position)
            scene.frame_set(integer, subframe=position - integer)
            return capture_blender_sample(handle, (position - 1) / fps,
                                          contacts=contacts, part_labels=self.part_labels)

        def capture():
            for position in range(1, count + 1):
                contacts = baked_supports(position) if baked_supports else (
                    self.contacts_at(position) if self.contacts_at else ())
                yield capture_at(position, contacts)

        try:
            certificate = None
            if self.collision_scene._shapes:
                try:
                    certificate = BlenderSweepBounds(handle, count)
                except (UncertifiedPath, np.linalg.LinAlgError):
                    pass

            def interval(previous, current, work, index):
                if certificate is None:
                    return _interval(previous, current, self.collision_scene, self.policy, work, 'sampled')
                try:
                    bounds = certificate.interval(index)
                except (UncertifiedPath, np.linalg.LinAlgError):
                    return _interval(previous, current, self.collision_scene, self.policy, work, 'sampled')
                return _bisect_blender(previous, current, index + 1, index + 2, bounds, self.collision_scene,
                                       self.policy, work, capture_at)

            report = yield from _review_sample_frames(capture(), self.collision_scene, self.policy,
                                                      self.cancelled, interval)
            verify_collision_snapshot(scene, self.collision_scene.snapshot, self.candidate)
            return report
        finally:
            scene.frame_set(frame, subframe=subframe)

    def discard(self):
        from .objects import discard_candidate_objects

        if self.candidate is not None:
            discard_candidate_objects(self.candidate)
