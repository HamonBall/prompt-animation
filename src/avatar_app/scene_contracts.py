"""Versioned prop geometry and scene transactions, independent of Blender."""
from dataclasses import dataclass, replace
import math
from typing import Annotated, Literal

from .motion import Surface
from .movement_library import contracts as c
from .movement_library.spatial import normalize, rotate


MAX_MESHES = 64
MAX_TRIANGLES = 10_000
MAX_MATERIALS = 16
RADIAL_SEGMENTS = 16
SPHERE_LATITUDE_INTERVALS = 8
TRIANGLES = {
    'box': 12, 'plane': 2,
    'sphere': 2 * RADIAL_SEGMENTS * (SPHERE_LATITUDE_INTERVALS - 1),
    'cylinder': 2 * RADIAL_SEGMENTS + 2 * (RADIAL_SEGMENTS - 2),
}
IDENTITY = (1, 0, 0, 0)
OBJECT_ID_PATTERN = r'obj\.[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,58}[A-Za-z0-9])?'
ObjectId = Annotated[str, c.Rule(pattern=OBJECT_ID_PATTERN)]
MaterialKey = Annotated[str, c.Rule(pattern=r'material\.[A-Za-z0-9][A-Za-z0-9_.-]{0,50}')]
ObjectVersion = Annotated[int, c.Rule(minimum=1)]
Primitive = Literal['box', 'plane', 'sphere', 'cylinder']
Kind = Literal['box', 'plane', 'sphere', 'cylinder', 'chair', 'stool', 'table', 'platform']
Dimensions = tuple[c.Number, c.Number] | c.Vector3
Pair = tuple[c.Number, c.Number]
Anchor = Literal['sole', 'heel', 'forefoot', 'knee', 'palm', 'pelvis', 'back']
TOP_ANCHORS = ('sole', 'heel', 'forefoot', 'knee', 'palm', 'pelvis', 'back')
SEAT_ANCHORS = ('pelvis',)


@dataclass(frozen=True)
class Placement(c.Record):
    position: c.Vector3
    orientation: c.Quaternion = IDENTITY
    frame: Literal['world'] = 'world'

    def _validate(self):
        c.quaternion(self.orientation)


@dataclass(frozen=True)
class RequestProvenance(c.Record):
    clause_ids: Annotated[tuple[c.ID, ...], c.Rule(min_length=1, max_length=c.MAX_INSTANCES)]
    intent: Literal['scene_add', 'interaction']

    def _validate(self):
        c.distinct(self.clause_ids, None)


def _validate_dimensions(kind, dimensions):
    if len(dimensions) != (2 if kind == 'plane' else 3):
        c.fail('INVALID_PARAMETER', 'A plane needs width and depth; a solid needs three dimensions')
    if any(not 0 < dimension <= 10 for dimension in dimensions):
        c.fail('RESOURCE_LIMIT', 'Every applicable dimension must be positive and at most 10 metres')
    if ((kind in ('sphere', 'cylinder') and dimensions[0] != dimensions[1])
            or (kind == 'sphere' and dimensions[0] != dimensions[2])):
        c.fail('INVALID_PARAMETER', 'Sphere and cylinder cross-sections use one diameter')


@dataclass(frozen=True)
class ObjectSpec(c.Record):
    object_id: ObjectId
    version: ObjectVersion
    kind: Kind
    dimensions: Dimensions
    placement: Placement
    material: MaterialKey
    owned_generated: bool
    provenance: RequestProvenance | None
    unit: Literal['metre'] = 'metre'

    def _validate(self):
        _validate_dimensions(self.kind, self.dimensions)
        for _, kind, dimensions, _ in _children(self):
            _validate_dimensions(kind, dimensions)
        c.position_budget(self.placement.position, self.placement.frame, self.unit)
        if self.owned_generated and self.provenance is None:
            c.fail('INVALID_PARAMETER', 'Generated props require explicit request provenance')


@dataclass(frozen=True)
class VisiblePart(c.Record):
    part_id: c.ID
    kind: Primitive
    dimensions: Dimensions
    placement: Placement
    material: MaterialKey

    def _validate(self):
        _validate_dimensions(self.kind, self.dimensions)

    @property
    def triangles(self):
        return TRIANGLES[self.kind]


@dataclass(frozen=True)
class CollisionProxy(c.Record):
    proxy_id: c.ID
    object_id: ObjectId
    object_version: ObjectVersion
    visible_part_id: c.ID
    kind: Primitive
    dimensions: Dimensions
    placement: Placement
    local_min: c.Vector3
    local_max: c.Vector3

    def _validate(self):
        _validate_dimensions(self.kind, self.dimensions)
        half = _half_dimensions(self.dimensions)
        if self.local_min != tuple(-v for v in half) or self.local_max != half:
            c.fail('INVALID_PARAMETER', 'Collision proxy bounds must match its centered primitive')


@dataclass(frozen=True)
class CollisionIssue(c.Record):
    interval_s: Pair
    avatar_part: c.ID
    object_id: ObjectId
    object_version: ObjectVersion
    proxy_id: c.ID
    kind: Literal['intersection', 'penetration', 'collision_uncertain']
    method: c.ID
    classification: Literal['definite', 'conservative']
    clearance_m: c.Number | None = None
    penetration_m: c.Number | None = None

    def _validate(self):
        if not 0 <= self.interval_s[0] <= self.interval_s[1] <= c.MAX_SECONDS:
            c.fail('INVALID_PARAMETER', 'Collision interval lies outside the motion timeline')
        if self.penetration_m is not None and self.penetration_m < 0:
            c.fail('INVALID_PARAMETER', 'Penetration depth must be nonnegative')


@dataclass(frozen=True)
class SurfaceSpec(c.Record):
    surface_id: c.ID
    object_id: ObjectId
    object_version: ObjectVersion
    visible_part_id: c.ID
    placement: Placement
    normal: c.Vector3
    region: Literal['rectangle', 'disk']
    size: Pair
    contact_capability: Literal['horizontal_top', 'visual_collision_only']
    anchor_kinds: tuple[Anchor, ...]

    def _validate(self):
        if any(not 0 < value <= 10 for value in self.size) or (
                self.region == 'disk' and self.size[0] != self.size[1]):
            c.fail('INVALID_PARAMETER', 'Invalid bounded support region')
        expected = rotate(normalize(self.placement.orientation), (0, 0, 1))
        if any(abs(a - b) > 1e-8 for a, b in zip(self.normal, expected)):
            c.fail('INVALID_PARAMETER', 'Surface normal must match its transform')
        if self.contact_capability == 'horizontal_top':
            if not self.anchor_kinds or not _horizontal(expected):
                c.fail('INVALID_PARAMETER', 'Contact surfaces must have an upward horizontal top')
        elif self.anchor_kinds:
            c.fail('INVALID_PARAMETER', 'Visual/collision-only surfaces cannot declare support anchors')
        c.distinct(self.anchor_kinds, None)


@dataclass(frozen=True)
class Landmark(c.Record):
    landmark_id: c.ID
    kind: Literal['seat_center', 'top_center']
    surface_id: c.ID
    placement: Placement


@dataclass(frozen=True)
class ObjectDescription(c.Record):
    spec: ObjectSpec
    visible_parts: tuple[VisiblePart, ...]
    collision_proxies: tuple[CollisionProxy, ...]
    surfaces: tuple[SurfaceSpec, ...]
    landmarks: tuple[Landmark, ...]


def _world(placement, offset):
    orientation = normalize(placement.orientation)
    position = tuple(p + d for p, d in zip(placement.position, rotate(orientation, offset)))
    return Placement(position, orientation)


def _horizontal(normal):
    return math.hypot(*normal[:2]) <= 1e-8 and normal[2] > 0


def _half_dimensions(dimensions):
    return tuple(value / 2 for value in (*dimensions, 0)[:3])


def _children(spec):
    """Return primitive dimensions and center offsets in the prop's frame."""
    w, d = spec.dimensions[:2]
    if spec.kind == 'plane':
        return (('body', 'plane', (w, d), (0, 0, 0)),)
    h = spec.dimensions[2]
    if spec.kind in TRIANGLES:
        return (('body', spec.kind, spec.dimensions, (0, 0, h / 2)),)
    if spec.kind == 'platform':
        return (('deck', 'box', (w, d, h), (0, 0, h / 2)),)

    is_seat = spec.kind in ('chair', 'stool')
    top = h * .52 if spec.kind == 'chair' else h
    thickness = top * .1
    leg_height = top - thickness
    parts = [('seat' if is_seat else 'top', 'box', (w, d, thickness), (0, 0, top - thickness / 2))]
    if spec.kind == 'chair':
        parts.append(('back', 'box', (w, d * .08, h - top), (0, -d * .46, (h + top) / 2)))
    for name, x, y in (('front-left', -1, 1), ('front-right', 1, 1),
                       ('rear-left', -1, -1), ('rear-right', 1, -1)):
        parts.append((name, 'box', (w * .12, d * .12, leg_height),
                      (x * w * .44, y * d * .44, leg_height / 2)))
    return tuple(parts)


def describe_object(spec: ObjectSpec) -> ObjectDescription:
    parts, proxies, surfaces, landmarks = [], [], [], []
    for name, kind, dimensions, offset in _children(spec):
        part_id = f'{spec.object_id}.{name}'
        part = VisiblePart(part_id, kind, dimensions, _world(spec.placement, offset), spec.material)
        parts.append(part)
        half = _half_dimensions(dimensions)
        proxies.append(CollisionProxy(f'{part_id}.proxy', spec.object_id, spec.version, part_id,
                                      kind, dimensions, part.placement, tuple(-v for v in half), half))
        if name not in ('body', 'deck', 'seat', 'top') or kind == 'sphere':
            continue
        # The chair back occupies the rear eight percent of the seat top.
        back_depth = dimensions[1] * .08 if spec.kind == 'chair' else 0
        top = _world(part.placement, (0, back_depth / 2, half[2]))
        normal = rotate(top.orientation, (0, 0, 1))
        horizontal = _horizontal(normal)
        anchors = (SEAT_ANCHORS if name == 'seat' else TOP_ANCHORS) if horizontal else ()
        # A regular cylinder mesh is faceted. Use its inscribed disk for contact.
        if kind == 'cylinder':
            diameter = dimensions[0] * math.cos(math.pi / RADIAL_SEGMENTS)
            region, size = 'disk', (diameter, diameter)
        else:
            region, size = 'rectangle', (dimensions[0], dimensions[1] - back_depth)
        surface = SurfaceSpec(f'{part_id}.support', spec.object_id, spec.version, part_id, top, normal,
                              region, size,
                              'horizontal_top' if horizontal else 'visual_collision_only', anchors)
        surfaces.append(surface)
        landmarks.append(Landmark(f'{part_id}.center', 'seat_center' if name == 'seat' else 'top_center',
                                  surface.surface_id, top))
    return ObjectDescription(spec, tuple(parts), tuple(proxies), tuple(surfaces), tuple(landmarks))


def contact_surface(surface: SurfaceSpec, anchor: Anchor, *, name: c.ID | None = None) -> Surface:
    """Return an inscribed world-aligned region for the existing contact solver."""
    if surface.contact_capability != 'horizontal_top' or anchor not in surface.anchor_kinds:
        c.fail('UNRESOLVED_SURFACE', 'This object top does not support the requested anchor')
    if name is not None:
        c.check_type(name, c.ID, 'surface.name')
        if name == 'floor':
            c.fail('INVALID_PARAMETER', 'Object supports cannot replace the preview floor')
    w, d = surface.size
    if surface.region == 'disk':
        width = depth = w / math.sqrt(2)
    else:
        x, y, _ = rotate(surface.placement.orientation, (1, 0, 0))
        a, b = abs(x), abs(y)
        width, depth = (w, d) if a >= b else (d, w)
        scale = min(1., w / (a * width + b * depth), d / (b * width + a * depth))
        width, depth = width * scale, depth * scale
    x, y, z = surface.placement.position
    if any(abs(coordinate) > 20 for coordinate in (x, y, z)):
        c.fail('UNRESOLVED_SURFACE', 'This object top is outside the contact solver workspace')
    if name == 'seat' and (not 0 <= z <= 2 or min(width, depth) < .1):
        c.fail('UNRESOLVED_SURFACE', 'This object top is outside the legacy seat height or size range')
    return Surface(name or surface.surface_id, z, (x, y), (width, depth))


@dataclass(frozen=True)
class SceneBudget:
    meshes: int
    triangles: int
    materials: int


def scene_budget(objects: tuple[ObjectSpec, ...]) -> SceneBudget:
    meshes = triangles = 0
    materials = set()
    for spec in objects:
        if not spec.owned_generated:
            continue
        children = _children(spec)
        meshes += len(children)
        triangles += sum(TRIANGLES[kind] for _, kind, _, _ in children)
        materials.add(spec.material)
        if meshes > MAX_MESHES or triangles > MAX_TRIANGLES or len(materials) > MAX_MATERIALS:
            c.fail('RESOURCE_LIMIT', 'Expanded scene exceeds its generated prop budget',
                   details={'meshes': meshes, 'triangles': triangles, 'materials': len(materials)})
    return SceneBudget(meshes, triangles, len(materials))


@dataclass(frozen=True)
class SceneSnapshot(c.Record):
    revision: c.Version
    objects: Annotated[tuple[ObjectSpec, ...], c.Rule(max_length=1024)] = ()
    selected_object_id: ObjectId | None = None

    def _validate(self):
        c.distinct(self.objects, 'object_id')
        if self.selected_object_id is not None and not any(
                item.object_id == self.selected_object_id for item in self.objects):
            c.fail('UNKNOWN_ID', 'Selected object is unavailable in this snapshot')
        scene_budget(self.objects)


@dataclass(frozen=True)
class ObjectVersionRef(c.Record):
    object_id: ObjectId
    version: ObjectVersion


@dataclass(frozen=True)
class ScenePatch(c.Record):
    transaction_id: c.ID
    base_revision: c.Version
    add: Annotated[tuple[ObjectSpec, ...], c.Rule(max_length=MAX_MESHES)] = ()
    update: Annotated[tuple[ObjectSpec, ...], c.Rule(max_length=MAX_MESHES)] = ()
    remove: Annotated[tuple[ObjectVersionRef, ...], c.Rule(max_length=MAX_MESHES)] = ()

    def _validate(self):
        c.distinct((*self.add, *self.update, *self.remove), 'object_id')
        if any(not spec.owned_generated for spec in (*self.add, *self.update)):
            c.fail('INVALID_PARAMETER', 'Scene patches may add or update only owned generated props')
        if any(spec.version != 1 for spec in self.add):
            c.fail('VERSION_MISMATCH', 'New objects must start at version 1')


def apply_scene_patch(snapshot: SceneSnapshot, patch: ScenePatch) -> SceneSnapshot:
    """Return the validated candidate snapshot. Publication is owned by the caller."""
    if patch.base_revision != snapshot.revision:
        c.fail('STALE_REVISION', 'Scene patch targets a different scene revision')
    objects = {item.object_id: item for item in snapshot.objects}
    for change in (*patch.update, *patch.remove):
        current = objects.get(change.object_id)
        if current is None:
            c.fail('UNKNOWN_ID', f'Object {change.object_id} is unavailable')
        if not current.owned_generated:
            c.fail('CONSTRAINT_CONFLICT', f'Object {change.object_id} is user-owned')
        expected = current.version + (1 if isinstance(change, ObjectSpec) else 0)
        if change.version != expected:
            c.fail('VERSION_MISMATCH', f'Object {change.object_id} has a different version')
    for ref in patch.remove:
        del objects[ref.object_id]
    for spec in patch.update:
        objects[spec.object_id] = spec
    for spec in patch.add:
        if spec.object_id in objects:
            c.fail('CONSTRAINT_CONFLICT', f'Object {spec.object_id} already exists')
        objects[spec.object_id] = spec
    if not (patch.add or patch.update or patch.remove):
        return snapshot
    selection = snapshot.selected_object_id if snapshot.selected_object_id in objects else None
    return replace(snapshot, revision=snapshot.revision + 1, objects=tuple(objects.values()),
                   selected_object_id=selection)


RECORD_TYPES = (Placement, RequestProvenance, ObjectSpec, VisiblePart, CollisionProxy,
                CollisionIssue, SurfaceSpec, Landmark, ObjectDescription, SceneSnapshot,
                ObjectVersionRef, ScenePatch)


def dumps(record):
    return c.dumps(record, record_types=RECORD_TYPES)


def loads(record_type, text):
    record = c.loads(record_type, text, record_types=RECORD_TYPES)
    if record_type is ObjectDescription and record != describe_object(record.spec):
        c.fail('INVALID_SCHEMA', 'Object description must exactly match its authoritative spec')
    return record


def json_schema(record_type):
    return c.json_schema(record_type, record_types=RECORD_TYPES, namespace='scene')
