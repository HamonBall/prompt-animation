"""Low-poly Blender props with explicit staging, publication and discard."""
from dataclasses import dataclass
import math
from threading import current_thread, main_thread
from types import MappingProxyType

import bpy
from mathutils import Quaternion, Vector

from .. import scene_contracts as scene_data
from ..movement_library.contracts import fail


_SNAPSHOT = 'avatar_prop_snapshot_v1'
_PART = 'avatar_prop_part_id'
_OBJECT = 'avatar_prop_object_id'
_VERSION = 'avatar_prop_version'
_MATERIAL = 'avatar_prop_material_key'
_PALETTE = {
    'material.default': (.37, .45, .51),
    'material.preview-seat': (.25, .31, .36),
    'material.oak': (.47, .28, .14),
    'material.walnut': (.23, .13, .08),
    'material.sand': (.63, .49, .32),
    'material.ivory': (.78, .77, .70),
    'material.charcoal': (.10, .12, .14),
    'material.slate': (.26, .32, .40),
    'material.rust': (.53, .21, .14),
    'material.ochre': (.63, .39, .12),
    'material.olive': (.31, .37, .18),
    'material.moss': (.20, .37, .27),
    'material.teal': (.17, .40, .39),
    'material.blue': (.20, .32, .57),
    'material.plum': (.40, .24, .38),
    'material.clay': (.57, .34, .29),
}
_RING = tuple((math.cos(math.tau * i / scene_data.RADIAL_SEGMENTS),
               math.sin(math.tau * i / scene_data.RADIAL_SEGMENTS))
              for i in range(scene_data.RADIAL_SEGMENTS))
_PENDING = {}


@dataclass(frozen=True)
class CandidateObjects:
    scene: bpy.types.Scene
    snapshot: scene_data.SceneSnapshot
    descriptions: tuple[scene_data.ObjectDescription, ...]
    objects_by_part: MappingProxyType
    _base: scene_data.SceneSnapshot
    _base_collection: bpy.types.Collection | None
    _collection: bpy.types.Collection
    _created: tuple[bpy.types.Object, ...]

    @property
    def surfaces(self):
        return tuple(surface for item in self.descriptions for surface in item.surfaces)

    @property
    def collision_proxies(self):
        return tuple(proxy for item in self.descriptions for proxy in item.collision_proxies)


def _main_thread():
    if current_thread() is not main_thread():
        raise RuntimeError('Blender props must be managed on the main thread')


def _geometry(part):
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


def _material(key):
    existing = [mat for mat in bpy.data.materials if mat.get(_MATERIAL) == key]
    if len(existing) > 1:
        fail('CONSTRAINT_CONFLICT', f'Duplicate generated material {key}')
    if existing:
        return existing[0]
    color = (*_PALETTE[key], 1)
    mat = bpy.data.materials.new(f'Avatar Prop {key.removeprefix("material.")}')
    try:
        mat[_MATERIAL] = key
        mat.diffuse_color = color
        mat.use_nodes = True
        mat.node_tree.nodes['Principled BSDF'].inputs['Base Color'].default_value = color
    except Exception:
        bpy.data.materials.remove(mat)
        raise
    return mat


def _remove_orphan(obj):
    if obj.users:
        return
    mesh = obj.data
    materials = tuple(mesh.materials)
    bpy.data.objects.remove(obj)
    if not mesh.users:
        bpy.data.meshes.remove(mesh)
    for mat in materials:
        if mat and mat.get(_MATERIAL) and not mat.users:
            bpy.data.materials.remove(mat)


def _dispose(collection, objects=None):
    objects = tuple(collection.objects) if objects is None else objects
    bpy.data.collections.remove(collection)
    for obj in objects:
        _remove_orphan(obj)


def _build_part(collection, spec, part):
    vertices, faces = _geometry(part)
    mesh = bpy.data.meshes.new(part.part_id)
    obj = None
    try:
        mesh.from_pydata(vertices, (), faces)
        if mesh.validate():
            fail('INVALID_PARAMETER', f'Blender rejected the topology of {part.part_id}')
        mesh.update()
        mesh.calc_loop_triangles()
        if len(mesh.loop_triangles) != part.triangles or any(
                not math.isfinite(face.area) or face.area <= 0 for face in mesh.polygons):
            fail('INVALID_PARAMETER', f'Blender mesh for {part.part_id} has invalid faces')
        obj = bpy.data.objects.new(part.part_id, mesh)
        obj[_PART], obj[_OBJECT], obj[_VERSION] = part.part_id, spec.object_id, spec.version
        obj.location = part.placement.position
        obj.rotation_mode = 'QUATERNION'
        obj.rotation_quaternion = part.placement.orientation
        mat = _material(part.material)
        try:
            mesh.materials.append(mat)
        except Exception:
            if not mat.users:
                bpy.data.materials.remove(mat)
            raise
        collection.objects.link(obj)
    except Exception:
        if obj:
            _remove_orphan(obj)
        else:
            bpy.data.meshes.remove(mesh)
        raise
    return obj


def _assert_part(obj, spec, part):
    if (obj.type != 'MESH' or obj.get(_PART) != part.part_id or obj.get(_OBJECT) != spec.object_id
            or obj.get(_VERSION) != spec.version
            or obj.parent or obj.modifiers or obj.constraints or obj.animation_data or obj.data.shape_keys
            or obj.rotation_mode != 'QUATERNION'
            or obj.location != Vector(part.placement.position)
            or obj.rotation_quaternion != Quaternion(part.placement.orientation)
            or obj.scale != Vector((1, 1, 1)) or obj.delta_scale != Vector((1, 1, 1))
            or obj.delta_location.length or obj.delta_rotation_quaternion != Quaternion()):
        fail('STALE_REVISION', f'Generated object {part.part_id} changed outside a scene patch')
    if len(obj.material_slots) != 1 or obj.material_slots[0].material is None or (
            obj.material_slots[0].material.get(_MATERIAL) != part.material):
        fail('STALE_REVISION', f'Generated object {part.part_id} lost its palette material')
    vertices, faces = _geometry(part)
    mesh = obj.data
    mesh.calc_loop_triangles()
    if (len(mesh.loop_triangles) != part.triangles or len(mesh.vertices) != len(vertices)
            or len(mesh.polygons) != len(faces)
            or any(vertex.co != Vector(expected) for vertex, expected in zip(mesh.vertices, vertices))
            or any(tuple(face.vertices) != expected for face, expected in zip(mesh.polygons, faces))):
        fail('STALE_REVISION', f'Generated mesh {part.part_id} differs from its spec')
    return len(mesh.loop_triangles)


def _descriptions(snapshot):
    return tuple(scene_data.describe_object(spec) for spec in snapshot.objects if spec.owned_generated)


def _check_geometry(descriptions, objects):
    expected = {part.part_id for item in descriptions for part in item.visible_parts}
    if set(objects) != expected:
        fail('STALE_REVISION', 'Generated collection does not match the scene snapshot')
    triangles = sum(_assert_part(objects[part.part_id], item.spec, part)
                    for item in descriptions for part in item.visible_parts)
    if triangles > scene_data.MAX_TRIANGLES:
        fail('RESOURCE_LIMIT', 'Blender-generated triangle budget exceeded')


def _committed(scene):
    collections = tuple(child for child in scene.collection.children if _SNAPSHOT in child)
    if not collections:
        return None, scene_data.SceneSnapshot(0), {}
    if len(collections) != 1:
        fail('CONSTRAINT_CONFLICT', 'Scene has more than one owned prop collection')
    collection, = collections
    snapshot = scene_data.loads(scene_data.SceneSnapshot, collection[_SNAPSHOT])
    objects = {obj.get(_PART): obj for obj in collection.objects}
    if (collection.users != 1 or collection.children or None in objects
            or len(objects) != len(collection.objects)
            or any(tuple(obj.users_collection) != (collection,) for obj in objects.values())):
        fail('CONSTRAINT_CONFLICT', 'Prop collection no longer has exclusive ownership')
    return collection, snapshot, objects


def scene_snapshot(scene):
    _main_thread()
    return _committed(scene)[1]


def build_objects(scene, specs, *, base_revision, transaction_id):
    """Stage additions with an explicit base revision."""
    return update_objects(scene, scene_data.ScenePatch(transaction_id, base_revision, add=specs))


def update_objects(scene, patch):
    """Stage an entire validated patch without changing the visible scene."""
    _main_thread()
    key = scene.as_pointer()
    if key in _PENDING:
        fail('CONSTRAINT_CONFLICT', 'Finish the existing staged scene patch first')
    old_collection, base, old_objects = _committed(scene)
    snapshot = scene_data.apply_scene_patch(base, patch)
    descriptions = _descriptions(snapshot)
    _check_geometry(_descriptions(base), old_objects)
    missing = {item.spec.material for item in descriptions} - _PALETTE.keys()
    if missing:
        fail('MISSING_CAPABILITY', 'Unknown prop palette keys: ' + ', '.join(sorted(missing)))
    unchanged = {item.object_id: item for item in base.objects}
    collection = bpy.data.collections.new('Avatar Preview Props')
    try:
        collection[_SNAPSHOT] = scene_data.dumps(snapshot)
        objects = {}
        for item in descriptions:
            retained = item.spec == unchanged.get(item.spec.object_id)
            for part in item.visible_parts:
                objects[part.part_id] = (old_objects[part.part_id] if retained else
                                         _build_part(collection, item.spec, part))
        _check_geometry(descriptions, objects)
        candidate = CandidateObjects(scene, snapshot, descriptions, MappingProxyType(objects),
                                     base, old_collection, collection, tuple(collection.objects))
        _PENDING[key] = candidate
    except Exception:
        _dispose(collection)
        raise
    return candidate


def discard_candidate_objects(candidate):
    """Release staged data. A committed or already discarded handle is a no-op."""
    _main_thread()
    key = candidate.scene.as_pointer()
    if _PENDING.get(key) is candidate:
        _dispose(candidate._collection, candidate._created)
        del _PENDING[key]


def _publish(scene, old, staged):
    scene.collection.children.link(staged)
    if old is not None:
        scene.collection.children.unlink(old)


def commit_candidate_objects(candidate):
    """Publish a staged candidate at the same live revision and retire replaced data."""
    _main_thread()
    scene = candidate.scene
    key = scene.as_pointer()
    if _PENDING.get(key) is not candidate:
        fail('STALE_REVISION', 'This object candidate is no longer staged')
    old = candidate._base_collection
    staged = candidate._collection
    live = None
    try:
        live, base, old_objects = _committed(scene)
        if live != old or base != candidate._base:
            fail('STALE_REVISION', 'Scene changed while this object candidate was staged')
        _check_geometry(_descriptions(base), old_objects)
        _check_geometry(candidate.descriptions, candidate.objects_by_part)
        if (staged.users or staged.children or set(staged.objects) != set(candidate._created)
                or staged.get(_SNAPSHOT) != scene_data.dumps(candidate.snapshot)):
            fail('CONSTRAINT_CONFLICT', 'Staged prop collection changed before publication')
        if candidate.snapshot == base:
            discard_candidate_objects(candidate)
            return base
        for obj in candidate.objects_by_part.values():
            if staged.objects.get(obj.name) != obj:
                staged.objects.link(obj)
        _publish(scene, old, staged)
    except Exception:
        if old is not None and live == old and scene.collection.children.get(old.name) is None:
            scene.collection.children.link(old)
        discard_candidate_objects(candidate)
        raise
    del _PENDING[key]
    if old is not None:
        _dispose(old)
    return candidate.snapshot


def discard_scene_objects(scene):
    """Release generated props when the owning preview scene is retired."""
    _main_thread()
    candidate = _PENDING.get(scene.as_pointer())
    if candidate is not None:
        discard_candidate_objects(candidate)
    collection, _, objects = _committed(scene)
    pointers = frozenset(obj.as_pointer() for obj in objects.values())
    if collection is not None:
        _dispose(collection)
    return pointers
