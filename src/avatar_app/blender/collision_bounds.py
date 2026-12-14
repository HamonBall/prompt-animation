"""Per-vertex speed bounds for Blender's supported baked armature path."""
from dataclasses import dataclass

import numpy as np


_CHANNELS = ('location', 'rotation_quaternion', 'scale')
_MAX_MESHES = 64
_MAX_VERTICES = 250_000
_MAX_FACES = 500_000
_MAX_FACE_SIDES = 16
_MAX_WEIGHTS = 32
_MAX_BONES = 512
_WORLD_PAD_M = 5e-5


class UncertifiedPath(ValueError):
    """The evaluated animation falls outside the derivative model."""


def _require(condition, reason):
    if not condition:
        raise UncertifiedPath(reason)


def _norm(matrix):
    return float(np.linalg.norm(matrix, ord=2))


def _matrix(value):
    result = np.asarray(value, dtype=np.float64)
    _require(np.isfinite(result).all(), 'nonfinite transform')
    return result


@dataclass(frozen=True)
class _AffineBound:
    linear: float
    linear_speed: float
    translation: float
    translation_speed: float

    def compose(self, child):
        return _AffineBound(
            self.linear * child.linear,
            self.linear_speed * child.linear + self.linear * child.linear_speed,
            self.translation + self.linear * child.translation,
            self.translation_speed + self.linear_speed * child.translation + self.linear * child.translation_speed,
        )


def _fixed(matrix):
    return _AffineBound(_norm(matrix[:3, :3]), 0., float(np.linalg.norm(matrix[:3, 3])), 0.)


def _rotation_speed(first, last):
    slope = last - first
    squared = float(slope @ slope)
    closest = np.clip(-float(first @ slope) / squared, 0., 1.) if squared else 0.
    minimum = float(np.linalg.norm(first + closest * slope))
    _require(minimum >= .1, 'near-singular quaternion interpolation')
    # Normalizing q projects q' onto the tangent plane and divides by |q|.
    # Spatial angular speed is twice the norm of the unit-quaternion derivative.
    return 2 * np.sqrt(squared) / minimum


@dataclass(frozen=True)
class _Channels:
    location: np.ndarray
    rotation: np.ndarray | None
    scale: np.ndarray

    def bound(self, index):
        loc = self.location[index:index + 2]
        scale = self.scale[index:index + 2]
        angular = _rotation_speed(*self.rotation[index:index + 2]) if self.rotation is not None else 0.
        size = float(np.max(np.abs(scale)))
        return _AffineBound(size, angular * size + float(np.max(np.abs(scale[1] - scale[0]))),
                            float(np.max(np.linalg.norm(loc, axis=1))), float(np.linalg.norm(loc[1] - loc[0])))


def _curves(rig, frames):
    animation = rig.animation_data
    if animation is None:
        return {}
    _require(not animation.drivers and not animation.use_tweak_mode
             and not (animation.use_nla and animation.nla_tracks), 'drivers or NLA')
    action = animation.action
    if action is None:
        return {}
    _require(not action.is_empty and len(action.layers) == 1 and animation.action_slot
             and animation.action_blend_type == 'REPLACE' and animation.action_influence == 1.
             and animation.action_extrapolation == 'HOLD',
             'unsupported action composition')
    strips = action.layers[0].strips
    _require(len(strips) == 1 and strips[0].type == 'KEYFRAME', 'unsupported action strip')
    bag = strips[0].channelbag(animation.action_slot)
    _require(bag is not None, 'action slot has no channel bag')
    curves = {}
    for curve in bag.fcurves:
        if curve.mute or (curve.group and curve.group.mute):
            continue
        key = (curve.data_path, curve.array_index)
        keys = curve.keyframe_points
        _require(key not in curves and keys and not curve.sampled_points and not curve.modifiers
                 and curve.is_valid and curve.extrapolation == 'CONSTANT'
                 and all(item.interpolation == 'LINEAR' for item in keys),
                 'action keys must use unmodified linear interpolation')
        coords = np.empty(len(keys) * 2, np.float32)
        keys.foreach_get('co', coords)
        times, values = coords.reshape((-1, 2)).T
        _require(np.isfinite(coords).all() and np.all(np.diff(times) > 0) and np.all(times == np.rint(times)),
                 'fractional, duplicated, or invalid action keys')
        curves[key] = np.interp(frames, times, values)
    return curves


def _channels(owner, curves, frames, *, connected=False):
    values = {}
    for name in _CHANNELS:
        value = getattr(owner, name)
        path = owner.path_from_id(name)
        keys = [curves.pop((path, i), None) for i in range(len(value))]
        has_keys = any(key is not None for key in keys)
        if name == 'rotation_quaternion' and owner.rotation_mode != 'QUATERNION':
            _require(not has_keys, 'keyed quaternion on a non-quaternion transform')
            values[name] = None
        elif name == 'location' and connected:
            values[name] = np.zeros((len(frames), 3))
        else:
            values[name] = np.column_stack([np.full(len(frames), component) if key is None else key
                                            for key, component in zip(keys, value, strict=True)])
            _require(np.isfinite(values[name]).all(), 'nonfinite action channel')
    return _Channels(*(values[name] for name in _CHANNELS))


def _static_hierarchy(obj, stop=None):
    while obj is not None and obj != stop:
        animation = obj.animation_data
        _require(not obj.constraints and not (animation and (animation.action or animation.drivers
                 or animation.nla_tracks)) and (obj.parent is None or obj.parent_type == 'OBJECT'),
                 'animated or constrained object hierarchy')
        obj = obj.parent
    return stop is not None and obj == stop


@dataclass(frozen=True)
class _Bone:
    parent: int | None
    offset: _AffineBound
    inverse_rest: np.ndarray
    channels: _Channels


@dataclass(frozen=True)
class _Influence:
    bone: int
    vertices: np.ndarray
    rest_radii: np.ndarray


@dataclass(frozen=True)
class _Skin:
    mesh_id: str
    faces: np.ndarray
    input_radii: np.ndarray
    world_vertices: np.ndarray
    rig_child: bool
    influences: tuple[_Influence, ...]


@dataclass(frozen=True)
class SweptSkin:
    """Fixed polygon topology with per-vertex displacement budgets in metres."""
    mesh_id: str
    faces: np.ndarray
    speeds: np.ndarray

    def padding(self, span):
        # Float32 evaluated Blender endpoints need a small world-space guard.
        return _WORLD_PAD_M + self.speeds * (span / 2) * 1.001


def _face_table(mesh):
    polygons = mesh.polygons
    _require(0 < len(mesh.vertices) <= _MAX_VERTICES and 0 < len(polygons) <= _MAX_FACES,
             'skin topology exceeds certification budget')
    lengths, starts = (np.empty(len(polygons), dtype=np.int32) for _ in range(2))
    polygons.foreach_get('loop_total', lengths)
    polygons.foreach_get('loop_start', starts)
    width = int(lengths.max())
    _require(lengths.min() >= 3 and width <= _MAX_FACE_SIDES, 'unsupported skin polygon size')
    indices = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get('vertex_index', indices)
    # Retain original polygons even if Blender changes a triangulation diagonal.
    return indices[starts[:, None] + np.minimum(np.arange(width), lengths[:, None] - 1)]


def _skin(obj, index, rig, deform, bones):
    child = _static_hierarchy(obj, stop=rig)
    mesh = obj.data
    _require(obj.mode == 'OBJECT' and mesh.shape_keys is None and not mesh.animation_data,
             'unsupported mesh edit state, animation or shape keys')
    modifiers = tuple(modifier for modifier in obj.modifiers if modifier.show_viewport)
    _require(len(modifiers) <= 1, 'unsupported skin modifier stack')
    influences = ()
    vertices = np.empty(len(mesh.vertices) * 3, np.float32)
    faces = _face_table(mesh)
    mesh.vertices.foreach_get('co', vertices)
    vertices = vertices.reshape(-1, 3).astype(np.float64)
    _require(np.isfinite(vertices).all(), 'nonfinite bind mesh')
    world = _matrix(obj.matrix_world)
    relative = _matrix(rig.matrix_world.inverted() @ obj.matrix_world)
    rig_points = vertices @ relative[:3, :3].T + relative[:3, 3]
    if modifiers:
        modifier, = modifiers
        _require(modifier.type == 'ARMATURE' and modifier.object == rig and modifier.use_vertex_groups
                 and not modifier.use_bone_envelopes and not modifier.use_deform_preserve_volume
                 and not modifier.vertex_group and not modifier.use_multi_modifier, 'unsupported skin deformation')
        bone_map = {group.index: deform[group.name] for group in obj.vertex_groups if group.name in deform}
        grouped = {bone: [] for bone in bone_map.values()}
        for vertex in mesh.vertices:
            _require(len(vertex.groups) <= _MAX_WEIGHTS, 'vertex exceeds skin weight budget')
            for entry in vertex.groups:
                _require(np.isfinite(entry.weight) and entry.weight >= 0., 'invalid skin weight')
                if entry.weight > 0 and entry.group in bone_map:
                    grouped[bone_map[entry.group]].append(vertex.index)
        collected = []
        for bone, indices in grouped.items():
            if indices:
                inverse = bones[bone].inverse_rest
                local = rig_points[indices] @ inverse[:3, :3].T + inverse[:3, 3]
                collected.append(_Influence(bone, np.asarray(indices), np.linalg.norm(local, axis=1)))
        influences = tuple(collected)
    return _Skin(f'avatar.mesh.{index}', faces, np.linalg.norm(rig_points, axis=1),
                 vertices @ world[:3, :3].T + world[:3, 3], child, influences)


class BlenderSweepBounds:
    """Audit the animation once and derive bounded displacement per keyed interval."""

    def __init__(self, handle, count):
        import bpy

        scene = handle.scene
        _require(bpy.app.version[:2] == (5, 1) and bpy.context.scene == scene
                 and scene.render.frame_map_old == scene.render.frame_map_new, 'unsupported evaluation timeline')
        _require(not any((bpy.app.handlers.frame_change_pre, bpy.app.handlers.frame_change_post,
                          bpy.app.handlers.depsgraph_update_pre, bpy.app.handlers.depsgraph_update_post)),
                 'external Blender evaluation handlers')
        rig = handle.rig
        _require(not rig.constraints and not rig.data.animation_data and rig.data.pose_position == 'POSE'
                 and (rig.parent is None or rig.parent_type == 'OBJECT'),
                 'unsupported armature object')
        _static_hierarchy(rig.parent)
        bones = tuple(rig.pose.bones)
        _require(len(bones) <= _MAX_BONES, 'armature exceeds certification budget')
        frames = np.arange(1, count + 1)
        curves = _curves(rig, frames)
        animated_root = any(path in _CHANNELS and np.any(np.diff(values))
                            for (path, _), values in curves.items())
        self.root_curves = _channels(rig, curves, frames)
        self.root_parent = np.eye(4) if rig.parent is None else _matrix(
            rig.parent.matrix_world @ rig.matrix_parent_inverse)
        self.root_world = _matrix(rig.matrix_world)
        self.root_dynamic = animated_root
        if animated_root:
            delta_rotation = rig.delta_rotation_quaternion if rig.rotation_mode == 'QUATERNION' else rig.delta_rotation_euler
            expected = (1, 0, 0, 0) if rig.rotation_mode == 'QUATERNION' else (0, 0, 0)
            _require(tuple(rig.delta_scale) == (1, 1, 1) and tuple(delta_rotation) == expected
                     and rig.delta_location.length == 0, 'animated armature uses delta transforms')

        bone_map = {bone.name: index for index, bone in enumerate(bones)}
        deform = {bone.name: index for index, bone in enumerate(bones) if bone.bone.use_deform}
        specs = []
        for index, bone in enumerate(bones):
            parent = bone_map[bone.parent.name] if bone.parent else None
            rest = _matrix(bone.bone.matrix_local)
            _require(not bone.constraints and bone.bone.bbone_segments == 1 and not bone.bone.use_envelope_multiply
                     and bone.bone.inherit_scale == 'FULL' and bone.bone.use_inherit_rotation
                     and bone.bone.use_local_location and (parent is None or parent < index),
                     'nonstandard pose bone inheritance, constraints or deform settings')
            offset = rest if bone.parent is None else np.linalg.solve(_matrix(bone.parent.bone.matrix_local), rest)
            specs.append(_Bone(parent, _fixed(offset), np.linalg.inv(rest),
                               _channels(bone, curves, frames, connected=bone.bone.use_connect)))
        _require(not curves, 'action contains unsupported animated properties')
        self.bones = tuple(specs)
        meshes = tuple((index, obj) for index, obj in enumerate(handle.objects) if obj.type == 'MESH')
        _require(len(meshes) <= _MAX_MESHES
                 and sum(len(obj.data.vertices) for _, obj in meshes) <= _MAX_VERTICES
                 and sum(len(obj.data.polygons) for _, obj in meshes) <= _MAX_FACES,
                 'skin certification budget')
        _require(all(bpy.context.view_layer.objects.get(obj.name) == obj for _, obj in meshes),
                 'skin mesh is outside the evaluated view layer')
        self.skins = tuple(_skin(obj, index, rig, deform, self.bones) for index, obj in meshes)

    def interval(self, index):
        """Bound metres per frame throughout one integer-key interval."""
        root = (_fixed(self.root_parent).compose(self.root_curves.bound(index)) if self.root_dynamic
                else _fixed(self.root_world))
        transforms = []
        for bone in self.bones:
            parent = root if bone.parent is None else transforms[bone.parent]
            transforms.append(parent.compose(bone.offset).compose(bone.channels.bound(index)))

        detached = self.root_dynamic and any(not skin.rig_child and skin.influences for skin in self.skins)
        if detached:
            scales = self.root_curves.scale[index:index + 2]
            _require(np.all(scales[0] * scales[1] > 0) and np.min(np.abs(scales)) >= 1e-6,
                     'singular armature scale interval')
            inverse_root = _norm(np.linalg.inv(self.root_parent[:3, :3])) / float(np.min(np.abs(scales)))
            root_origin = (self.root_parent[:3, :3] @ self.root_curves.location[index]
                           + self.root_parent[:3, 3])

        result = []
        for skin in self.skins:
            speed = (root.translation_speed + root.linear_speed * skin.input_radii if skin.rig_child
                     else np.zeros(len(skin.world_vertices)))
            if detached and not skin.rig_child and skin.influences:
                # An independently parented mesh is transformed into the animated
                # armature's coordinates before deformation. Bound the inverse
                # transform as well as the forward weighted bone transforms.
                rig_radius = inverse_root * (np.linalg.norm(skin.world_vertices - root_origin, axis=1)
                                             + root.translation_speed)
                rig_speed = inverse_root * (root.translation_speed + root.linear_speed * rig_radius)
            for influence in skin.influences:
                transform = transforms[influence.bone]
                indices = influence.vertices
                if detached and not skin.rig_child:
                    inverse = self.bones[influence.bone].inverse_rest
                    singular = _norm(inverse[:3, :3])
                    radius = singular * rig_radius[indices] + np.linalg.norm(inverse[:3, 3])
                    input_speed = singular * rig_speed[indices]
                else:
                    radius = influence.rest_radii
                    input_speed = 0.
                bound = transform.translation_speed + transform.linear_speed * radius + transform.linear * input_speed
                # Linear, nonnegative normalized weights preserve the maximum
                # speed bound of the contributing transforms.
                np.maximum.at(speed, indices, bound)
            _require(np.isfinite(speed).all(), 'nonfinite vertex speed bound')
            result.append(SweptSkin(skin.mesh_id, skin.faces, speed))
        return tuple(result)
