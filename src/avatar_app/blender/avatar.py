from dataclasses import dataclass, field
from pathlib import Path
import re
import bpy
from mathutils import Vector
from .geometry import mesh_points
from .objects import discard_scene_objects


REQUIRED = ('Hips', 'Spine', 'Head', 'LeftArm', 'LeftForeArm', 'LeftHand',
            'RightArm', 'RightForeArm', 'RightHand', 'LeftUpLeg', 'LeftLeg',
            'LeftFoot', 'RightUpLeg', 'RightLeg', 'RightFoot')

OPTIONAL = ('Spine1', 'Spine2', 'Neck') + tuple(
    side + suffix for side in ('Left', 'Right') for suffix in (
        'Shoulder', 'ToeBase', 'Toe_End',
        *(f'Hand{finger}{part}' for finger in ('Thumb', 'Index', 'Middle', 'Ring', 'Pinky')
          for part in range(1, 5)),
        *(f'{segment}Twist{index}' for segment in ('Arm', 'ForeArm', 'UpLeg', 'Leg')
          for index in ('', '1', '2', '3'))))


def map_mixamo_bones(rig):
    """Existing core mapping plus optional named anatomy; never create bones."""
    names = {}
    for bone in rig.pose.bones:
        key = re.sub(r'[^a-z0-9]', '', bone.name.lower().split(':')[-1]).removeprefix('mixamorig')
        if key in names:
            raise ValueError(f'Ambiguous bone mapping: {key}')
        names[key] = bone
    missing = [name for name in REQUIRED if name.lower() not in names]
    if missing:
        raise ValueError('Unsupported rig; missing: ' + ', '.join(missing))
    return {name: names[re.sub(r'[^a-z0-9]', '', name.lower())]
            for name in REQUIRED + OPTIONAL if re.sub(r'[^a-z0-9]', '', name.lower()) in names}


@dataclass
class AvatarHandle:
    scene: object
    rig: object
    bones: dict
    height: float
    up: Vector
    forward: Vector
    right: Vector
    objects: list
    source_actions: tuple = ()
    environment: list = field(default_factory=list)
    surfaces: tuple = ()


def import_avatar(path: str, import_motion=False) -> AvatarHandle:
    path = Path(path).expanduser().resolve()
    if not path.is_file() or path.suffix.lower() != '.fbx':
        raise ValueError('Choose an existing Mixamo-rigged .fbx file.')
    previous = bpy.context.window.scene if bpy.context.window else bpy.context.scene
    scene = bpy.data.scenes.new('Avatar Preview')
    # Import operators use the current window's scene, including background mode.
    bpy.context.window.scene = scene
    before = set(bpy.data.objects)
    try:
        # Posing uses the skeleton and mesh, not FBX user metadata. Some supplied
        # files contain Short properties that Blender's importer cannot read.
        actions_before = set(bpy.data.actions)
        bpy.ops.import_scene.fbx(filepath=str(path), use_anim=import_motion,
                                 use_image_search=True, use_custom_props=False,
                                 automatic_bone_orientation=False)
        objects = list(set(bpy.data.objects) - before)
        rigs = [obj for obj in objects if obj.type == 'ARMATURE']
        if len(rigs) != 1:
            raise ValueError('Expected exactly one armature in the FBX.')
        rig = rigs[0]
        mapped = map_mixamo_bones(rig)
        # Legacy retargeting iterates this mapping. Optional discovery must not
        # silently start animating additional fingers/clavicles/toes in that path.
        bones = {name:mapped[name] for name in REQUIRED + ('Spine1','Spine2','Neck') if name in mapped}
        source_actions = tuple(action for action in bpy.data.actions if action not in actions_before)
        for obj in objects:
            obj.animation_data_clear()
        for bone in rig.pose.bones:
            bone.matrix_basis.identity()
        bpy.context.view_layer.update()
        # Normalize the whole imported hierarchy together; meshes and materials stay intact.
        root = bpy.data.objects.new('Avatar Scale', None)
        scene.collection.objects.link(root)
        for obj in objects:
            if obj.parent is None:
                world = obj.matrix_world.copy()
                obj.parent = root
                obj.matrix_world = world
        anatomical_up = (rig.matrix_world.to_3x3()
                         @ (bones['Head'].head - bones['Hips'].head)).normalized()
        root.rotation_mode = 'QUATERNION'
        root.rotation_quaternion = anatomical_up.rotation_difference(Vector((0, 0, 1)))
        bpy.context.view_layer.update()
        graph = bpy.context.evaluated_depsgraph_get()
        skin = [mesh_points(obj, graph) for obj in objects if obj.type == 'MESH']
        if not skin:
            raise ValueError('No avatar mesh was found.')
        low = min(float(p[:, 2].min()) for p in skin)
        high = max(float(p[:, 2].max()) for p in skin)
        if high - low < 1e-6:
            raise ValueError('The avatar has no measurable height.')
        factor = 1.8 / (high - low)
        root.scale = (factor,) * 3
        root.location.z = -low * factor
        bpy.context.view_layer.update()
        up = (rig.matrix_world.inverted().to_3x3() @ Vector((0, 0, 1))).normalized()
        right = (bones['RightArm'].head - bones['LeftArm'].head).normalized()
        forward = up.cross(right).normalized()
        height = (bones['Head'].tail - bones['LeftFoot'].head).dot(up)
        if height <= 0:
            raise ValueError('Cannot determine a humanoid standing height.')
        return AvatarHandle(scene, rig, bones, height, up, forward, right, objects + [root], source_actions)
    except Exception:
        bpy.context.window.scene = previous
        for obj in list(set(bpy.data.objects) - before):
            bpy.data.objects.remove(obj, do_unlink=True)
        bpy.data.scenes.remove(scene)
        raise


def discard_avatar(handle):
    owned = [(obj.as_pointer(), obj) for obj in handle.objects + handle.environment]
    removed = discard_scene_objects(handle.scene)
    for pointer, obj in owned:
        if pointer not in removed:
            bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.scenes.remove(handle.scene)
    for action in handle.source_actions:
        if action.users == 0:
            bpy.data.actions.remove(action)
