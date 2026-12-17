"""Calibrate and apply fixed palm support without changing existing rig profiles."""
from dataclasses import replace
import math

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import rig_profile as rp
from .hand_mechanics import rotate_bone
from .geometry import support_skin_height
from .pose import axes, position_hand
from ..movement_library import contracts as c
from ..movement_library.spatial import palm_rotation

MARKER = 'support_contacts_v1:weighted_skin_points'


def support_part(anchor):
    side = anchor.split('.')[0]
    if anchor.endswith('.palm'):
        return side + '_hand'
    if anchor.endswith('.knee.support'):
        return side + '_knee'
    return side


def body_contact_point(handle, profile, anchor, surface, *, offset_xy=(0, 0), height_at=None):
    """Use the calibrated horizontal reference and the evaluated skin height."""
    position = Vector(rp.measure_endpoint(handle, profile, anchor))
    position.z = (height_at(handle, anchor, surface, offset_xy) if height_at
                  else support_skin_height(handle, support_part(anchor), surface, offset_xy))
    if not math.isfinite(position.z):
        c.fail('ENTRY_MISMATCH', 'No contact skin lies over the resolved surface',
               details={'anchor_id': anchor, 'surface_id': surface.name})
    return position


def calibrate_support(handle, profile):
    rp._binding(handle, profile)
    if profile.version != 8:
        c.fail('VERSION_MISMATCH', 'Skin support extends the profile-8 contact calibration')
    if MARKER in profile.calibration_provenance.evidence:
        return profile
    landmarks = {item.id: item for item in profile.landmarks}
    basis = rp._character_basis(handle)
    points = []
    controls = []
    references = [
        ('pelvis.support', 'pelvis', -basis.col[2], ('pelvis', 'left.thigh', 'right.thigh'), .13),
        ('back.support', 'torso', -basis.col[1], ('torso', 'spine.mid', 'spine.upper'), .13),
    ]
    for side in ('left', 'right'):
        references.append((side + '.knee.support', side + '.shin', basis.col[1],
                           (side + '.shin', side + '.thigh'), .055))
        name = side + '.palm'
        if name + '.normal' in landmarks:
            normal = (basis @ Vector(landmarks[name + '.normal'].position)).normalized()
            references.append((name, side + '.wrist', normal, (side + '.wrist',), .20))
    mappings = {item.semantic_id: item.source_bones[0] for item in profile.rest_to_semantic_mappings}
    skin = list(rp._rest_skin(handle))
    for name, chain, normal, chains, radius in references:
        _, bone = rp._joint(handle, profile, chain)
        origin = rp._rest_world(handle, bone).translation
        names = {mappings[item] for item in chains if item in mappings}
        palm = name.endswith('.palm')
        group_indices = {}
        for obj in handle.objects:
            if obj.type == 'MESH':
                group_indices[obj.name] = {group.index for group in obj.vertex_groups
                                           if group.name in names or (palm and group.name.startswith(bone.name))}
        samples = []
        for obj, vertex, point in skin:
            offset = point - origin
            if offset.length <= profile.height_m * radius and any(
                    weight.group in group_indices[obj.name] and weight.weight > .2 for weight in vertex.groups):
                samples.append(offset)
        if not samples:
            continue
        outer = max(point.dot(normal) for point in samples)
        face = [point for point in samples if point.dot(normal) >= outer - .005]
        midpoint = sum(face, Vector((0, 0, 0))) / len(face)
        midpoint += normal * (outer - midpoint.dot(normal))
        points.append(c.Landmark(name, chain, tuple(basis.transposed() @ midpoint), 'joint:' + chain, 'metre'))
        key = name + '.position'
        controls.append(c.ControlSpec(key, 'metre', 'vector', 3, ('world',), chain, 'measure.' + key))
    return replace(profile, landmarks=profile.landmarks + tuple(points), controls=profile.controls + tuple(controls),
                   capabilities=tuple(sorted(set(profile.capabilities) | {item.capability for item in controls})),
                   calibration_provenance=replace(profile.calibration_provenance,
                                                  evidence=profile.calibration_provenance.evidence + (MARKER,)))


def _table_elbow(handle, side, wrist, frame_axes):
    """Choose a landing elbow on the calibrated reach circle above the wrist."""
    upper = handle.bones[side.title() + 'Arm'].head
    elbow = handle.bones[side.title() + 'ForeArm'].head
    hand = handle.bones[side.title() + 'Hand'].head
    upper_length, lower_length = (elbow - upper).length, (hand - elbow).length
    delta = wrist - upper
    distance = delta.length
    if not abs(upper_length - lower_length) < distance < upper_length + lower_length:
        c.fail('UNSUPPORTED_GOAL', 'The table landing is unreachable in the calibrated arm frame')
    axis = delta.normalized()
    along = (upper_length**2 - lower_length**2 + distance**2) / (2 * distance)
    center = upper + along * axis
    radius = math.sqrt(upper_length**2 - along**2)
    world_up = handle.rig.matrix_world.inverted().to_3x3() @ Vector((0, 0, 1))
    clearance, normal = .055 * world_up.length, world_up.normalized()
    vertical = normal - normal.dot(axis) * axis
    if vertical.length < 1e-5:
        c.fail('UNSUPPORTED_GOAL', 'The table landing needs a nonvertical arm approach')
    height_ratio = ((wrist - center).dot(normal) + clearance) / (radius * vertical.length)
    height_ratio = min(1., max(-1., height_ratio))
    vertical.normalize()
    lateral = axis.cross(vertical).normalized()
    right, forward, _ = frame_axes
    if lateral.dot((right if side == 'right' else -right) - .35 * forward) < 0:
        lateral.negate()
    direction = vertical * height_ratio + lateral * math.sqrt(1 - height_ratio**2)
    return axis, direction, center + radius * direction


def apply_palm(adapter, side, target, weight, *, approach_phase=None):
    """Place the calibrated palm point with its outward normal facing the surface."""
    handle, profile = adapter.handle, adapter.profile
    key = side + '.hand'
    wrist = Vector(rp.measure_endpoint(handle, profile, key))
    palm = Vector(rp.measure_endpoint(handle, profile, side + '.palm'))
    orientation = Quaternion(rp.measure_orientation(handle, profile, key))
    forward = orientation @ Vector((0, 1, 0))
    if approach_phase is not None:
        shoulder = handle.rig.matrix_world @ handle.bones[side.title() + 'Arm'].head
        forward = Vector(target) - shoulder
    forward.z = 0
    if forward.length < 1e-5:
        forward = rp.semantic_frame(handle, profile, 'pelvis').to_3x3().col[1].copy()
        forward.z = 0
    landing = Quaternion(palm_rotation(tuple(forward), (0, 0, -1)))
    desired = orientation.slerp(landing, weight)
    rotation_weight = None
    goal = palm.lerp(Vector(target), weight)
    if approach_phase is not None:
        from .motion import contact_ease

        # Clear the table edge before reaching across it. Each leg starts and
        # ends with zero velocity so the landing remains a measured hold.
        height = max(palm.z, target[2] + .07)
        lifted = Vector((palm.x, palm.y, height))
        elbow = handle.rig.matrix_world @ handle.bones[side.title() + 'ForeArm'].head
        upper_length, lower_length = (elbow - shoulder).length, (wrist - elbow).length
        elbow_limit = adapter.limits[side + '.elbow.flexion'].maximum - 1
        min_reach_sq = (upper_length**2 + lower_length**2
                        + 2 * upper_length * lower_length * math.cos(math.radians(elbow_limit)))
        lift_axis = lifted - palm + wrist - shoulder
        if lift_axis.length_squared < min_reach_sq:
            ahead = rp.semantic_frame(handle, profile, 'pelvis').to_3x3().col[1].copy()
            ahead.z = 0
            ahead.normalize()
            projection = lift_axis.dot(ahead)
            # Move the lift waypoint forward by the distance needed to leave
            # room for the elbow bend before crossing the table edge.
            lead = math.sqrt(projection**2 + min_reach_sq - lift_axis.length_squared) - projection
            lifted += lead * ahead
        hover = Vector((target[0], target[1], height))
        landing_point = Vector((target[0], target[1], target[2] + .0008))
        matrix = handle.rig.matrix_world
        inverse = matrix.inverted()
        frame_axes = axes(handle)
        palm_offset = orientation.conjugated() @ (palm - wrist)
        landing_wrist = inverse @ (landing_point - landing @ palm_offset)
        _, _, imagined_elbow = _table_elbow(handle, side, landing_wrist, frame_axes)
        lower = matrix.to_3x3() @ (landing_wrist - imagined_elbow)
        lower.z = 0
        if lower.length > 1e-5:
            # Align the unrequested tabletop yaw toward the arriving forearm.
            heading = forward.normalized().lerp(lower.normalized(), .5)
            if heading.length > 1e-5:
                landing = Quaternion(palm_rotation(tuple(heading), (0, 0, -1)))
        landing_wrist = inverse @ (landing_point - landing @ palm_offset)
        landing_axis, landing_bend, _ = _table_elbow(handle, side, landing_wrist, frame_axes)
        if approach_phase < .45:
            phase = approach_phase / .45
        elif approach_phase < .75:
            phase = 1 + (approach_phase - .45) / .30
        else:
            phase = 2 + (approach_phase - .75) / .25
        if phase < 1:
            # Start gently near a straight elbow where wrist displacement
            # produces a disproportionately large bend-angle change.
            slow_start = phase**4 * (35 + phase * (-84 + phase * (70 - 20 * phase)))
            goal = palm.lerp(lifted, slow_start)
        elif phase < 2:
            goal = lifted.lerp(hover, contact_ease(phase - 1))
        else:
            goal = hover.lerp(landing_point, contact_ease(phase - 2))
        # Settle the elbow toward its landing plane before flattening the
        # palm. The wrist follows its forearm through the early lift and reach.
        pole_weight = contact_ease(min(1., max(0., (approach_phase - .34) / .37)))
        rotation_weight = contact_ease(min(1., max(0., (phase - 1.3) / .95)))
        desired = orientation.slerp(landing, rotation_weight)
    wrist_goal = goal - (desired @ orientation.conjugated()) @ (palm - wrist)
    adapter._check_reach(key + '.position', wrist_goal)
    if (wrist_goal - wrist).length > 1e-6:
        side_title = side.title()
        upper = handle.bones[side_title + 'Arm']
        elbow = handle.bones[side_title + 'ForeArm']
        axis = (handle.rig.matrix_world.inverted() @ wrist_goal - upper.head).normalized()
        bend = elbow.head - upper.head
        pole = elbow.head if (bend - axis * bend.dot(axis)).length > 1e-5 else None
        frame_axes = axes(handle)
        if rotation_weight is not None:
            right, forward_axis, up = frame_axes
            sign = 1 if side == 'right' else -1
            inverse = handle.rig.matrix_world.inverted()
            entry_axis = (inverse @ wrist - upper.head).normalized()
            entry_bend = bend - entry_axis * bend.dot(entry_axis)
            if entry_bend.length < 1e-5:
                preferred = sign * right - .65 * up + .2 * forward_axis
                entry_bend = preferred - entry_axis * preferred.dot(entry_axis)
            entry_bend.normalize()
            transported = entry_axis.rotation_difference(landing_axis) @ entry_bend
            # Interpolate the angle around the reach axis. A straight blend
            # of pole positions can pass through the axis and flip the elbow.
            turn = math.atan2(landing_axis.dot(transported.cross(landing_bend)), transported.dot(landing_bend))
            direction = entry_axis.rotation_difference(axis) @ entry_bend
            pole = upper.head + Quaternion(axis, turn * pole_weight) @ direction
        position_hand(handle, side_title, handle.rig.matrix_world.inverted() @ wrist_goal, frame_axes, pole=pole)
    actual = Quaternion(rp.measure_orientation(handle, profile, key))
    if rotation_weight is not None:
        desired = actual.slerp(landing, rotation_weight)
    rotate_bone(adapter, side + '.wrist', desired @ actual.conjugated())
    for axis in ('flexion', 'deviation'):
        control = f'{side}.wrist.{axis}'
        measured = rp.measure_joint_angle(handle, profile, control)
        limit = adapter.limits[control]
        if not limit.minimum <= measured <= limit.maximum:
            c.fail('INVALID_PARAMETER', 'Palm support exceeds a calibrated wrist limit', control_id=control,
                   details={'actual_deg': measured, 'weight': weight, 'bounds_deg': (limit.minimum, limit.maximum)})
    if rotation_weight is not None and rotation_weight < 1:
        # Until the palm rotates into its final orientation, the waypoint
        # guides the wrist. The calibrated palm is measured at landing.
        return wrist_goal + (desired @ orientation.conjugated()) @ (palm - wrist)
    return goal


def place_crawl_knees(handle, profile, targets, floor):
    """Fit pelvis height and roll to two knee points while keeping both shanks oriented."""
    from .kinematics import aim

    world = handle.rig.matrix_world
    inverse = world.inverted()
    hips = handle.bones['Hips']
    base = world @ hips.matrix
    pivot = base.translation
    heading = rp.semantic_frame(handle, profile, 'pelvis').to_3x3().col[2].copy()
    heading.z = 0
    heading.normalize()
    legs = []
    for anchor, goal in targets:
        side = anchor.split('.')[0].title()
        upper, lower = (handle.bones[side + part] for part in ('UpLeg', 'Leg'))
        hip, knee = world @ upper.head, world @ lower.head
        skin = body_contact_point(handle, profile, anchor, floor)
        legs.append((anchor, upper, lower, hip - pivot, (knee - hip).length,
                     lower.matrix.to_quaternion().copy(), Vector(goal), Vector(goal) + knee - skin))

    height, roll = 0., 0.
    for _ in range(7):
        for _ in range(8):
            rotation = Quaternion(heading, roll)
            equations = []
            for _, _, _, offset, length, _, _, knee in legs:
                offset = rotation @ offset
                delta = pivot + offset + Vector((0, 0, height)) - knee
                unit = delta.normalized()
                equations.append((delta.length - length, unit.z, unit.dot(heading.cross(offset))))
            left, right = equations
            if max(abs(left[0]), abs(right[0])) < 1e-6:
                break
            determinant = left[1] * right[2] - right[1] * left[2]
            if abs(determinant) < 1e-6:
                c.fail('ENTRY_MISMATCH', 'Kneeling hips cannot resolve two independent knee heights')
            height -= (left[0] * right[2] - right[0] * left[2]) / determinant
            roll -= (left[1] * right[0] - right[1] * left[0]) / determinant
            if abs(height) > .12 or abs(roll) > .35:
                c.fail('INVALID_PARAMETER', 'Knee crawl needs an unreachable pelvis adjustment',
                       details={'height_m': height, 'roll_deg': math.degrees(roll)})
        rotation = Quaternion(heading, roll)
        hips.matrix = (inverse @ Matrix.Translation(pivot + Vector((0, 0, height)))
                       @ rotation.to_matrix().to_4x4() @ Matrix.Translation(-pivot) @ base)
        bpy.context.view_layer.update()
        worst = 0.
        for anchor, upper, lower, _, _, orientation, goal, knee in legs:
            aim(upper, inverse @ knee - upper.head)
            lower.matrix = Matrix.Translation(lower.head) @ orientation.to_matrix().to_4x4()
            bpy.context.view_layer.update()
            error = goal - body_contact_point(handle, profile, anchor, floor)
            worst = max(worst, error.length)
            knee += error
        if worst < .0005:
            return
    c.fail('INVALID_PARAMETER', 'Knee crawl could not settle the knee contact points',
           details={'error_m': worst})


def apply_crawl_knees(adapter, requested, events, time_s):
    """Resolve both knee contacts before the hand tracks are applied."""
    from .motion import contact_ease
    from ..movement_library.coordinated import KNEE_CRAWL_ANCHORS

    handle, profile = adapter.handle, adapter.profile
    floor = adapter.fixed_surfaces['floor']
    targets = []
    for anchor in KNEE_CRAWL_ANCHORS[2:]:
        reference = Vector(rp.measure_endpoint(handle, profile, anchor))
        skin = body_contact_point(handle, profile, anchor, floor)
        nominal = Vector(requested[anchor + '.position']) + skin - reference
        event = next((event for event in events if event.anchor_id == anchor), None)
        if event is not None:
            acquire = (time_s - event.interval.start_s) / event.acquire_s if event.acquire_s else 1.
            release = (event.interval.end_s - time_s) / event.release_s if event.release_s else 1.
            nominal = nominal.lerp(Vector(event.target_world_v1), contact_ease(min(1., acquire, release)))
        targets.append((anchor, nominal))
    place_crawl_knees(handle, profile, targets, floor)
