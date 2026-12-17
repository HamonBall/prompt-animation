"""Stage composition, contact solving, candidate review and transactional commit."""
from dataclasses import dataclass, asdict, replace
import math
import bpy
from mathutils import Matrix, Quaternion, Vector
from ..models import PlanError
from ..movement_library.contracts import ExecutableMotion, MAX_INSTANCES, MAX_SAMPLES, MotionContractError, fail, to_dict
from ..movement_library.compiler import LegacySamplingCursor, sample_motion, sample_legacy_frame as compose_frame, value_error
from .primitive import FragmentAdapter
from ..motion import ActionPlan, validate_action, sample_controls, schedule, blend_control
from ..pose import LIMITS, PosePlan, validate_pose, serialize_pose
from .pose import target_pose, axes, position_hand, ground_pose, frame_transition, rotate_bone, contacts
from .kinematics import solve_leg
from .geometry import skin_bounds, seat_penetration, support_floor, support_skin_height


PART_BONES = {'left_foot': 'LeftFoot', 'right_foot': 'RightFoot',
              'left_hand': 'LeftHand', 'right_hand': 'RightHand',
              'pelvis': 'Hips', 'back': 'Spine'}


def contact_ease(t):
    t = min(1.0, max(0.0, t))
    return 35*t**4 - 84*t**5 + 70*t**6 - 20*t**7


def palm_frame(handle, side):
    hand = handle.bones[side+'Hand']
    def finger(suffix):
        return next((b.bone.head_local for b in handle.rig.pose.bones if b.name.endswith(side+'Hand'+suffix)), None)
    index, pinky, middle = finger('Index1'), finger('Pinky1'), finger('Middle1')
    right, forward, up = axes(handle)
    if index is None or pinky is None or middle is None:
        return Matrix((right, forward, up)).transposed().to_quaternion()
    rest = hand.bone.matrix_local.to_3x3().inverted()
    width = (rest @ (index-pinky)).normalized()
    length = rest @ (middle-hand.bone.head_local)
    length = (length-width*length.dot(width)).normalized()
    local = Matrix((width, length, width.cross(length))).transposed()
    target_width = right * (1 if side == 'Left' else -1)
    target = Matrix((target_width, forward, target_width.cross(forward))).transposed()
    return (target @ local.transposed()).to_quaternion()


@dataclass(frozen=True)
class MotionIssue:
    kind: str
    frame: int
    body_part: str
    measured: float | None
    limit: float | None
    stage: str = ''


@dataclass(frozen=True)
class PropMotionIssue(MotionIssue):
    object_id: str = ''
    object_version: int = 0
    proxy_id: str = ''
    interval_s: tuple = ()
    method: str = ''
    classification: str = ''
    clearance_m: float | None = None


@dataclass
class MotionReview:
    issues: list
    metrics: dict

    @property
    def passed(self):
        return not self.issues

    def to_dict(self):
        return {'passed': self.passed, 'metrics': self.metrics,
                'issues': [asdict(issue) for issue in self.issues]}


def mesh_floor(handle):
    return skin_bounds(handle)[0].z


def review_samples(samples, height=1.8, fps=30):
    """Deterministic whole-timeline checks; report worst sample per kind/body/stage."""
    worst = {}
    metrics = {'floor_penetration_m': 0.0, 'surface_penetration_m': 0.0, 'contact_error_m': 0.0,
               'joint_speed_deg_s': 0.0, 'joint_acceleration_deg_s2': 0.0,
               'root_step_m': 0.0, 'frames': len(samples)}
    previous = None
    last_velocities = {}
    def issue(kind, frame, part, measured, limit, stage):
        if measured > limit:
            key = kind, part, stage
            item = MotionIssue(kind, frame, part, measured, limit, stage)
            if key not in worst or measured > worst[key].measured:
                worst[key] = item
    for sample in samples:
        frame, stage = sample['frame'], sample.get('stage', '')
        penetration = max(0.0, -sample['floor'])
        metrics['floor_penetration_m'] = max(metrics['floor_penetration_m'], penetration)
        issue('floor_penetration', frame, 'mesh', penetration, .003, stage)
        for surface, penetration in sample.get('surfaces', {}).items():
            metrics['surface_penetration_m'] = max(metrics['surface_penetration_m'], penetration)
            issue('surface_penetration', frame, surface, penetration, .003, stage)
        for part, error in sample.get('contacts', {}).items():
            metrics['contact_error_m'] = max(metrics['contact_error_m'], error)
            issue('contact_drift', frame, part, error, .025, stage)
        if previous:
            step = (sample['root'] - previous['root']).length
            metrics['root_step_m'] = max(metrics['root_step_m'], step)
            issue('root_discontinuity', frame, 'pelvis', step, height * .08, stage)
            for part, q in sample['rotations'].items():
                delta = q @ previous['rotations'][part].conjugated()
                if delta.w < 0:
                    delta.negate()
                velocity = delta.axis * delta.angle * fps
                speed = math.degrees(velocity.length)
                metrics['joint_speed_deg_s'] = max(metrics['joint_speed_deg_s'], speed)
                issue('abrupt_joint_change', frame, part, speed, 360, stage)
                if part in last_velocities:
                    acceleration = math.degrees((velocity-last_velocities[part]).length) * fps
                    metrics['joint_acceleration_deg_s2'] = max(metrics['joint_acceleration_deg_s2'], acceleration)
                    issue('joint_acceleration', frame, part, acceleration, 3000, stage)
                last_velocities[part] = velocity
        previous = sample
    return MotionReview(list(worst.values()), metrics)


def capture_sample(handle, frame, stage='', errors=None):
    rig = handle.rig
    for bone in rig.pose.bones:
        if not all(math.isfinite(v) for row in bone.matrix_basis for v in row):
            raise PlanError('The candidate has invalid joint transforms.')
    return {'frame': frame, 'stage': stage, 'floor': mesh_floor(handle),
            'root': rig.matrix_world @ handle.bones['Hips'].head,
            'rotations': {k: b.matrix.to_quaternion() for k, b in handle.bones.items()},
            'contacts': errors or {}}


def review_existing(handle):
    old_frame = handle.scene.frame_current
    try:
        samples = []
        for frame in range(handle.scene.frame_start, handle.scene.frame_end + 1):
            handle.scene.frame_set(frame)
            samples.append(capture_sample(handle, frame))
        return review_samples(samples, fps=handle.scene.render.fps)
    finally:
        handle.scene.frame_set(old_frame)


def check_completion(plan, samples, report):
    completed = []
    for stage, start, end in schedule(plan):
        sample = samples[min(len(samples) - 1, math.ceil(end * plan.fps))]
        if 'targets' in stage.completion:
            checked_parts = set()
            for key, target in stage.targets:
                if target is None or key == 'grounding':
                    continue
                prefix = next((part for part in ('root', 'torso', 'head', 'left_hand', 'right_hand',
                                                 'left_foot', 'right_foot') if key.startswith(part+'_')
                               and '_target_' not in key), None)
                if prefix:
                    if prefix in checked_parts:
                        continue
                    checked_parts.add(prefix)
                    expected = sample['desired_rotations'][prefix]
                    actual = sample['actual_rotations'][prefix]
                    error = math.degrees(actual.rotation_difference(expected).angle)
                    error = min(error, 360-error)
                    tolerance = 6
                else:
                    actual = sample['controls'].get(key)
                    error = abs(actual-target) if actual is not None else float('inf')
                    tolerance = .03 if key.startswith('pelvis_') else .015 if '_target_' in key else 6
                    if key.endswith('_azimuth'):
                        elevation_key = key.replace('_azimuth', '_elevation')
                        elevation = dict(stage.targets).get(elevation_key, sample['controls'].get(elevation_key, 0))
                        if elevation < 3 or elevation > 177:
                            continue
                        error = abs((actual-target+180) % 360 - 180)
                if error > tolerance:
                    report.issues.append(MotionIssue('incomplete_target', sample['frame'], key,
                                                     error, tolerance, stage.id))
        if stage.contacts:
            for c in stage.contacts:
                begin, finish = start + c.start * stage.duration, start + c.end * stage.duration
                reached = any(c.part in s['contacts'] and s['contacts'][c.part] <= .025
                              for s in samples if begin <= (s['frame'] - 1) / plan.fps <= finish)
                if not reached:
                    report.issues.append(MotionIssue('incomplete_contact', sample['frame'], c.part,
                                                     1, 0, stage.id))
        completed.append({'id': stage.id, 'end_frame': sample['frame'], 'conditions': stage.completion})
    report.metrics['completion'] = completed
    return report


def active_contacts(plan, time):
    result = []
    for stage, start, _ in schedule(plan):
        for index, c in enumerate(stage.contacts):
            begin, end = start + c.start * stage.duration, start + c.end * stage.duration
            if begin - 1e-8 <= time <= end + 1e-8:
                result.append(((stage.id, index), c, begin, end))
    # Adjacent attachment intervals share their boundary; use the later stage.
    unique = {c.part: (key, c, begin, end) for key, c, begin, end in result}
    return list(unique.values())


def keep_hand_above_floor(handle, side, pole=None):
    bone = handle.bones[side+'Hand']
    q = bone.matrix.to_quaternion()
    for _ in range(2):
        skin = support_skin_height(handle, side.lower()+'_hand')
        if skin >= -.0001 or not math.isfinite(skin):
            break
        lifted = bone.head + handle.rig.matrix_world.inverted().to_3x3() @ Vector((0, 0, -skin))
        position_hand(handle, side, lifted, axes(handle), pole=pole)
        bone.matrix = Matrix.Translation(bone.head) @ q.to_matrix().to_4x4()
        bpy.context.view_layer.update()


def set_contact(handle, constraint, target, foot_orientation, strength=1, elbow=None, leg_pole=None):
    bone = handle.bones[PART_BONES[constraint.part]]
    if constraint.part.endswith('_foot'):
        side = constraint.part.split('_')[0].title()
        solve_leg(handle, side, target, pole=leg_pole)
        bone.matrix = Matrix.Translation(bone.head) @ foot_orientation.to_matrix().to_4x4()
        bpy.context.view_layer.update()
    elif constraint.part.endswith('_hand'):
        if elbow is not None and constraint.surface == 'floor':
            world = handle.rig.matrix_world @ elbow
            height = (handle.rig.matrix_world.to_3x3() @ (handle.up * handle.height)).length
            safe_height = (constraint.clearance + .09) * height
            world.z += max(0, safe_height-world.z) * strength
            elbow = handle.rig.matrix_world.inverted() @ world
        position_hand(handle, constraint.part.split('_')[0].title(), target, axes(handle), pole=elbow)
        # Wrist support also orients the fingers along the surface, avoiding
        # a vertical hand driving the mesh below the floor.
        desired = handle._palm_frames[constraint.part.split('_')[0].title()]
        q = bone.matrix.to_quaternion().slerp(desired, strength)
        bone.matrix = Matrix.Translation(bone.head) @ q.to_matrix().to_4x4()
        bpy.context.view_layer.update()
        if constraint.surface == 'floor':
            # During release the wrist rises while the palm turns. Keep the
            # rotating fingers clear rather than lifting the entire torso.
            keep_hand_above_floor(handle, constraint.part.split('_')[0].title(), elbow)
    else:
        hips = handle.bones['Hips']
        matrix = hips.matrix.copy()
        matrix.translation += target - bone.head
        hips.matrix = matrix
        bpy.context.view_layer.update()


def linear_keys(action):
    for slot in action.slots:
        for layer in action.layers:
            for strip in layer.strips:
                bag = strip.channelbag(slot)
                if bag:
                    for curve in bag.fcurves:
                        for key in curve.keyframe_points:
                            key.interpolation = 'LINEAR'


def measured_controls(handle, values, origin):
    """Capture the solved ending state, including legs changed by contact IK."""
    from .pose import rotation
    result = dict(values)
    def delta(name):
        bone = handle.bones[name]
        return bone.matrix.to_quaternion() @ bone.bone.matrix_local.to_quaternion().conjugated()
    root_q = delta('Hips')
    spine = next(name for name in ('Spine2', 'Spine1', 'Spine') if name in handle.bones)
    torso_absolute = delta(spine)
    torso_q = torso_absolute @ root_q.conjugated()
    head_q = delta('Head') @ torso_absolute.conjugated()
    bases = [axes(handle), axes(handle, root_q), tuple(torso_q @ v for v in axes(handle, root_q))]
    for prefix, q, frame_axes in zip(('root', 'torso', 'head'), (root_q, torso_q, head_q), bases):
        basis = Matrix(frame_axes).transposed().to_quaternion()
        e = (basis.conjugated() @ q @ basis).to_euler('XYZ')
        result.update({prefix+'_pitch': -math.degrees(e.x), prefix+'_roll': math.degrees(e.y),
                       prefix+'_yaw': math.degrees(e.z)})
    frame_axes = axes(handle, root_q)
    right, forward, up = frame_axes
    for side, sign in (('Left', -1), ('Right', 1)):
        for part, bone_name in (('arm', 'Arm'), ('forearm', 'ForeArm'), ('thigh', 'UpLeg'), ('shin', 'Leg')):
            bone = handle.bones[side + bone_name]
            vector = (bone.tail - bone.head).normalized()
            result[side.lower() + '_' + part + '_elevation'] = math.degrees(math.acos(max(-1, min(1, -vector.dot(up)))))
            result[side.lower() + '_' + part + '_azimuth'] = math.degrees(math.atan2(vector.dot(forward), sign * vector.dot(right)))
        wrist = handle.bones[side+'Hand'].head - handle.bones['Hips'].head
        for axis, vector in zip(('side', 'forward', 'height'), frame_axes):
            result[side.lower()+'_hand_target_'+axis] = wrist.dot(vector) / handle.height
        foot = handle.bones[side+'Foot'].head - handle.bones[side+'Foot'].bone.head_local
        for axis, vector in zip(('side', 'forward', 'height'), axes(handle)):
            result[side.lower()+'_foot_target_'+axis] = foot.dot(vector) / handle.height
    delta = handle.bones['Hips'].head - origin
    right, forward, up = axes(handle)
    result.update(pelvis_side=delta.dot(right) / handle.height,
                  pelvis_forward=delta.dot(forward) / handle.height,
                  pelvis_drop=-delta.dot(up) / handle.height)
    return result


def observed_rotations(handle):
    def delta(name):
        bone = handle.bones[name]
        return bone.matrix.to_quaternion() @ bone.bone.matrix_local.to_quaternion().conjugated()
    root = delta('Hips')
    spine = delta(next(name for name in ('Spine2', 'Spine1', 'Spine') if name in handle.bones))
    return {'root': root, 'torso': spine @ root.conjugated(), 'head': delta('Head') @ spine.conjugated(),
            **{side.lower()+'_'+part.lower(): handle.bones[side+part].matrix.to_quaternion()
               for side in ('Left', 'Right') for part in ('Hand', 'Foot')}}



def key_pose(rig, frame):
    for bone in rig.pose.bones:
        for channel in ('location', 'rotation_quaternion', 'scale'):
            bone.keyframe_insert(channel, frame=frame, group=bone.name)


def check_measured_seam(previous, current):
    start, end = previous['snapshot'], current['snapshot']
    if set(start.active_contacts) != set(end.active_contacts):
        fail('ENTRY_MISMATCH', 'Continuation changed support at the shared frame')
    contacts = set(start.active_contacts)
    before = {anchor.anchor_id: anchor for anchor in start.contact_anchors if anchor.anchor_id in contacts}
    after = {anchor.anchor_id: anchor for anchor in end.contact_anchors if anchor.anchor_id in contacts}
    if any(before[key].surface_id != after[key].surface_id
           or value_error(before[key].position, after[key].position) > .001 for key in contacts):
        fail('ENTRY_MISMATCH', 'Continuation moved a planted anchor at the shared frame')
    if (previous['root'] - current['root']).length > .002 or any(
            value_error(tuple(rotation), tuple(current['rotations'][part]), 'quaternion') > .05
            for part, rotation in previous['rotations'].items()):
        fail('ENTRY_MISMATCH', 'Continuation changed the measured pose at the shared frame')


def bake_measured_sequence(handle, action, first, continuations, profile, progress, first_time_scale,
                           support_height=None):
    """Bake local compiled segments into an uncommitted action with shared seams."""
    samples, adapters, source_map = [], [], []
    offset, keyed_root = 0, False
    for index, continuation in enumerate((None, *continuations)):
        entry = samples[-1]['snapshot'] if index else first.entry_snapshot
        motion = continuation(entry) if index else first
        if not isinstance(motion, ExecutableMotion) or replace(
                motion.entry_snapshot, revision=entry.revision) != entry:
            fail('ENTRY_MISMATCH', 'Continuation must compile against the exact measured exit')
        scale = 1 if index else first_time_scale
        frames = round(motion.duration_s * first.fps * scale)
        if (motion.fps != first.fps or motion.loop is not None
                or abs(motion.duration_s * first.fps * scale - frames) > 1e-7):
            fail('UNSUPPORTED_GOAL', 'Measured segments require equal sample rates, frame boundaries and no loops')
        if offset + frames + 1 > MAX_SAMPLES:
            fail('RESOURCE_LIMIT', 'Measured sequence exceeds the shared sample budget')
        try:
            adapter = FragmentAdapter(handle, motion, profile, time_scale=scale, support_height=support_height)
        except MotionContractError as error:
            error.details.setdefault('segment', index)
            raise
        if index and adapter.moves_root and not keyed_root:
            fail('UNSUPPORTED_GOAL', 'This continuation needs an object-root track in the existing prefix')
        keyed_root |= adapter.moves_root
        adapters.append(adapter)
        source_map.extend(motion.source_map)
        for local in range(frames + 1):
            frame = offset + local + 1
            handle.scene.frame_set(frame)
            handle._skin_cache_enabled = True
            handle._skin_signature = None
            try:
                time_s = motion.duration_s if local == frames else local / (motion.fps * scale)
                sample = adapter.step(time_s, local + 1)
                if keyed_root:
                    sample['rotations']['object_root'] = handle.rig.matrix_world.to_quaternion()
            except MotionContractError as error:
                error.details.update(segment=index, frame=frame)
                raise
            sample['frame'] = frame
            details = sample['semantic_details']
            details.update(frame=frame, time_s=(frame - 1) / first.fps, segment=index)
            sample['snapshot'] = replace(sample['snapshot'], captured_time_s=details['time_s'])
            if index and local == 0:
                check_measured_seam(samples[-1], sample)
            else:
                key_pose(handle.rig, frame)
                if keyed_root:
                    for channel in ('location', 'rotation_quaternion', 'scale'):
                        handle.rig.keyframe_insert(channel, frame=frame, group='Object Root')
                samples.append(sample)
            handle._skin_cache_enabled = False
            fraction = (index + (local + 1) / (frames + 1)) / (len(continuations) + 1)
            progress(fraction)
            yield fraction
        offset += frames
    linear_keys(action)
    report = review_samples(samples, height=profile.height_m, fps=first.fps)
    for adapter in adapters:
        adapter.finish(report)
    report.metrics['semantic_frames'] = len(samples)
    return action, samples, report, tuple(source_map)


def bake_candidate_frames(handle, plan, repair_floor, progress, profile=None, continuations=(), time_scale=1,
                          resolved_surfaces=None, support_height=None):
    rig, scene = handle.rig, handle.scene
    typed = isinstance(plan, ExecutableMotion)
    adapter = (FragmentAdapter(handle, plan, profile, time_scale=time_scale, resolved_surfaces=resolved_surfaces,
                               support_height=support_height)
               if typed and not continuations else None)
    revision = plan.entry_snapshot.revision if typed else plan.revision
    action = bpy.data.actions.new(f'Avatar motion r{revision}')
    rig.animation_data.action = action
    try:
        if continuations:
            return (yield from bake_measured_sequence(handle, action, plan, continuations, profile, progress,
                                                      time_scale, support_height))
        if typed:
            samples = []
            count = math.ceil(plan.duration_s * plan.fps * time_scale - 1e-9)
            world_height = profile.height_m
        else:
            target_pose(handle, PosePlan())
            neutral_feet = {side: handle.bones[side + 'Foot'].head.copy() for side in ('Left', 'Right')}
            neutral_rotation = {side: handle.bones[side + 'Foot'].matrix.to_quaternion() for side in neutral_feet}
            handle._palm_frames = {side: palm_frame(handle, side) for side in ('Left', 'Right')}
            palm_padding = {}
            for side in ('Left', 'Right'):
                hand = handle.bones[side+'Hand']
                basis = hand.matrix_basis.copy()
                hand.matrix = Matrix.Translation(hand.head) @ handle._palm_frames[side].to_matrix().to_4x4()
                bpy.context.view_layer.update()
                padding = (rig.matrix_world @ hand.head).z - support_skin_height(handle, side.lower()+'_hand')
                if math.isfinite(padding):
                    palm_padding[side.lower()+'_hand'] = max(.005, padding)
                hand.matrix_basis = basis
                bpy.context.view_layer.update()
            control_origin = handle.bones['Hips'].head.copy()
            target_pose(handle, plan.initial)
            initial_support = contacts(plan.initial)
            initial_values = dict(plan.initial.values)
            starting_feet = {side: (handle.bones[side+'Foot'].head.copy()
                                   if side.lower()+'_foot_target_side' in initial_values else neutral_feet[side])
                             for side in ('Left', 'Right')}
            for side in initial_support:
                solve_leg(handle, side, starting_feet[side])
                foot = handle.bones[side + 'Foot']
                foot.matrix = Matrix.Translation(foot.head) @ neutral_rotation[side].to_matrix().to_4x4()
                bpy.context.view_layer.update()
            if not initial_support:
                ground_pose(handle, settle=bool(plan.initial.get('grounding', 1)))
            origin = handle.bones['Hips'].head.copy()
            world_height = (rig.matrix_world.to_3x3() @ (handle.up * handle.height)).length
            floor = {s.name: s.height for s in plan.surfaces}
            right, forward, up = axes(handle)
            rest_feet = {side: handle.bones[side.title() + 'Foot'].matrix.to_quaternion()
                         for side in ('left', 'right')}
            from ..motion import ContactConstraint
            cached = {}
            entry_anchors = {}
            foot_padding = {}
            elbow_poles = {side: handle.bones[side+'ForeArm'].head.copy() for side in ('Left', 'Right')}
            last_anchor = {side.lower() + '_foot': (0.0, ContactConstraint(side.lower() + '_foot'),
                                                   starting_feet[side], neutral_rotation[side])
                           for side in initial_support}
            samples = []
            # New wrist movement starts from measured coordinates at activation.
            # Future wrist targets must not constrain the preceding crouch.
            initial = dict(plan.initial.values)
            legacy_cursor = LegacySamplingCursor(initial, tuple(schedule(plan)))
            measured = measured_controls(handle, initial, control_origin)
            count = math.ceil(plan.duration * plan.fps)
        for i in range(count + 1):
            handle._skin_cache_enabled = True
            handle._skin_signature = None
            frame = i + 1
            scene.frame_set(frame)
            if typed:
                source_time = plan.duration_s if i == count else i / (plan.fps * time_scale)
                sample = adapter.step(source_time, frame)
                if time_scale != 1:
                    sample['semantic_details'].update(source_time_s=source_time, time_s=source_time * time_scale)
                    sample['snapshot'] = replace(sample['snapshot'], captured_time_s=source_time * time_scale)
                samples.append(sample)
            else:
                time = min(plan.duration, i / plan.fps)
                values = sample_motion(plan, time, measured, legacy_cursor)
                # At the first frame wrist chains may be exactly straight; use the rest pose.
                if not i:
                    values = dict(measured)
                    for key in list(values):
                        if '_target_' in key and key not in dict(plan.initial.values):
                            values.pop(key)
                target_pose(handle, PosePlan(tuple(sorted(values.items())), 'none'))
                desired_rotations = observed_rotations(handle)
                active = active_contacts(plan, time)
                for key, c, begin, end in active:
                    if key not in cached:
                        bone = handle.bones[PART_BONES[c.part]]
                        entry_anchors[key] = bone.head.copy()
                        target = bone.head.copy()
                        old = last_anchor.get(c.part)
                        if old and abs(old[0] - begin) < 1e-6 and old[1].surface == c.surface and old[1].position == c.position:
                            target = old[2].copy()
                        elif c.position is not None:
                            target = origin + handle.height * (right * c.position[0] + forward * c.position[1])
                        world = rig.matrix_world @ target
                        surface = next(s for s in plan.surfaces if s.name == c.surface)
                        if c.position is None and c.part in ('pelvis', 'back') and surface.center:
                            world.x, world.y = surface.center
                            if c.part == 'pelvis':
                                facing = (rig.matrix_world.to_3x3() @ forward).normalized()
                                extent = (surface.size[0]*abs(facing.x) + surface.size[1]*abs(facing.y))/2
                                # The pelvis sits on the forward half: centering the
                                # hip joint lets descending thighs pass through a
                                # high seat before the knee clears its front edge.
                                world += facing * extent * .55
                        if c.part.endswith('_foot'):
                            # Preserve the neutral ankle-to-sole offset on every
                            # surface; an elevated incoming foot is not floor support.
                            rest = handle.bones[c.part.split('_')[0].title() + 'Foot'].bone.head_local
                            world.z = floor[c.surface] + (rig.matrix_world @ rest).z
                        else:
                            world.z = floor[c.surface] + (palm_padding.get(c.part, c.clearance*world_height)
                                                         if c.part.endswith('_hand') else c.clearance*world_height)
                        target = rig.matrix_world.inverted() @ world
                        orientation = rest_feet[c.part.split('_')[0]] if c.part.endswith('_foot') else bone.matrix.to_quaternion()
                        cached[key] = target, orientation
                    target, orientation = cached[key]
                    last_anchor[c.part] = end, c, target, orientation
                # Resolve torso supports before extremities so limb IK uses corrected hips.
                active.sort(key=lambda item: 0 if item[1].part in ('pelvis', 'back') else 1)
                strengths = {}
                for key, c, begin, end in active:
                    if c.part not in ('pelvis', 'back') and not any(item[1].part.endswith('_foot') for item in active):
                        minimum = support_floor(handle)
                        if minimum < -.001:
                            hips = handle.bones['Hips']
                            matrix = hips.matrix.copy()
                            matrix.translation += rig.matrix_world.inverted().to_3x3() @ Vector((0, 0, -minimum))
                            hips.matrix = matrix
                            bpy.context.view_layer.update()
                    target, orientation = cached[key]
                    strength = 1.0
                    if c.part in ('pelvis', 'back'):
                        surface = next(s for s in plan.surfaces if s.name == c.surface)
                        bone_world = rig.matrix_world @ handle.bones[PART_BONES[c.part]].head
                        world = rig.matrix_world @ target
                        offset = world.x-bone_world.x, world.y-bone_world.y
                        # Only skin above the actual seat footprint can support it;
                        # the lower end of a descending thigh may be outside it.
                        skin = support_skin_height(handle, c.part, surface, offset)
                        if math.isfinite(skin):
                            # The skin offset changes as the body turns. Clearance
                            # is a fallback hint, not a reason to float above a seat.
                            world.z = floor[c.surface] + max(0.0, bone_world.z - skin)
                            target = rig.matrix_world.inverted() @ world
                            cached[key] = target, orientation
                    if c.part.endswith('_foot'):
                        target = target + rig.matrix_world.inverted().to_3x3() @ Vector(
                            (0, 0, foot_padding.get(c.part, 0)))
                    if not c.part.endswith('_foot'):
                        ramp = min(c.acquire, end - begin)
                        strength = min(1.0, max(0.0, (time - begin) / ramp))
                        if c.part.endswith('_hand'):
                            strength = min(strength, max(0.0, (end - time) / min(c.release, end-begin)))
                        strength = contact_ease(strength)
                        source = (entry_anchors[key] if c.part in ('pelvis', 'back') else
                                  handle.bones[PART_BONES[c.part]].head)
                        target = source.lerp(target, strength)
                    strengths[key] = strength
                    if strength > 1e-6:
                        set_contact(handle, c, target, orientation, strength,
                                    elbow_poles.get(c.part.split('_')[0].title()))
                active_parts = {c.part for _, c, _, _ in active}
                if active_parts & {'pelvis', 'back'} and not any(p.endswith('_foot') for p in active_parts):
                    # Collision avoidance continues after a supporting hand releases;
                    # ending a contact must not produce a one-frame solver jump.
                    for side in ('Left', 'Right'):
                        if side.lower()+'_hand' not in active_parts:
                            keep_hand_above_floor(handle, side, elbow_poles[side])
                for part, (end, _, _, held_rotation) in last_anchor.items():
                    if part.endswith('_foot') and part not in active_parts and 0 <= time - end < .6:
                        foot = handle.bones[PART_BONES[part]]
                        weight = contact_ease((time - end) / .6)
                        orientation = held_rotation.slerp(foot.matrix.to_quaternion(), weight)
                        foot.matrix = Matrix.Translation(foot.head) @ orientation.to_matrix().to_4x4()
                        bpy.context.view_layer.update()
                partial_floor_support = (active and all(c.surface == 'floor' for _, c, _, _ in active)
                                         and not any(strength >= .999 for strength in strengths.values()))
                if not active or partial_floor_support:
                    # A support being approached has not attached yet. Grounded
                    # moves retain real skin contact through that handoff; explicit
                    # airborne stages still preserve their clearance.
                    ground_pose(handle, settle=bool(values.get('grounding', 1)))
                surface_errors = {}
                for surface in plan.surfaces:
                    if surface.name != 'floor':
                        for _ in range(4):
                            penetration = seat_penetration(handle, surface)
                            if penetration <= .001:
                                break
                            hips = handle.bones['Hips']
                            matrix = hips.matrix.copy()
                            matrix.translation += rig.matrix_world.inverted().to_3x3() @ Vector((0, 0, penetration))
                            hips.matrix = matrix
                            bpy.context.view_layer.update()
                            for key, c, _, _ in active:
                                if c.part.endswith('_foot'):
                                    set_contact(handle, c, *cached[key])
                        surface_errors[surface.name] = seat_penetration(handle, surface)
                for _ in range(2 if repair_floor else 1):
                    if not active or mesh_floor(handle) >= -.001:
                        break
                    penetration = -mesh_floor(handle)
                    ground_pose(handle, settle=False)
                    for key, c, _, _ in active:
                        if c.part.endswith('_foot') or (c.part.endswith('_hand') and strengths[key] >= .999):
                            target, orientation = cached[key]
                            if c.part.endswith('_foot'):
                                foot_padding[c.part] = min(.02, foot_padding.get(c.part, 0) + penetration)
                                lift = rig.matrix_world.inverted().to_3x3() @ Vector((0, 0, foot_padding[c.part]))
                                target = target + lift
                            if strengths[key] > 1e-6:
                                set_contact(handle, c, target, orientation, strengths[key],
                                            elbow_poles.get(c.part.split('_')[0].title()))
                errors = {}
                for key, c, _, _ in active:
                    if strengths[key] < .999:
                        continue
                    delta = rig.matrix_world.to_3x3() @ (handle.bones[PART_BONES[c.part]].head - cached[key][0])
                    # Other skin can require a higher anchor after projection;
                    # the actual support gap is still checked independently.
                    if c.part in ('pelvis', 'back') or c.part.endswith('_hand'):
                        delta.z = min(0.0, delta.z)
                        surface = next(s for s in plan.surfaces if s.name == c.surface)
                        skin_gap = abs(support_skin_height(handle, c.part, surface) - floor[c.surface])
                        errors[c.part] = max(delta.length, skin_gap)
                    else:
                        surface = next(s for s in plan.surfaces if s.name == c.surface)
                        gap = abs(support_skin_height(handle, c.part, surface)-floor[c.surface])
                        errors[c.part] = max(delta.length, gap)
                stage_id = next((s.id for s, start, end in reversed(schedule(plan))
                                 if start <= time <= end), '')
                samples.append(capture_sample(handle, frame, stage_id, errors))
                samples[-1]['surfaces'] = surface_errors
                measured = measured_controls(handle, values, control_origin)
                samples[-1]['planned_controls'] = dict(values)
                samples[-1]['controls'] = dict(measured)
                # Expected body rotations come from the requested values, not from
                # the same rig measurements that are being validated.
                from .pose import rotation
                requested = PosePlan(tuple(values.items()))
                rq = rotation(requested, 'root', axes(handle))
                tq = rotation(requested, 'torso', axes(handle, rq))
                hq = rotation(requested, 'head', tuple(tq @ v for v in axes(handle, rq)))
                desired_rotations.update(root=rq, torso=tq, head=hq)
                samples[-1]['desired_rotations'] = desired_rotations
                samples[-1]['actual_rotations'] = observed_rotations(handle)
                elbow_poles = {side: handle.bones[side+'ForeArm'].head.copy() for side in ('Left', 'Right')}
            key_pose(rig, frame)
            if typed and adapter.moves_root:
                for channel in ('location', 'rotation_quaternion', 'scale'):
                    rig.keyframe_insert(channel, frame=frame, group='Object Root')
            progress((i + 1) / (count + 1))
            handle._skin_cache_enabled = False
            yield (i + 1) / (count + 1)
        linear_keys(action)
        report = review_samples(samples, height=world_height, fps=plan.fps)
        if typed:
            return action, samples, adapter.finish(report), plan.source_map
        return action, samples, check_completion(plan, samples, report), ()
    except BaseException:
        handle._skin_cache_enabled = False
        rig.animation_data.action = None
        bpy.data.actions.remove(action)
        raise


def _resolved_endpoint(plan, controls):
    final = plan.final_pose
    explicit = dict(final.values)
    solved_chains = {contact.part.split('_')[0] + '_' + part
                     for stage in plan.stages for contact in stage.contacts
                     for part in (('arm', 'forearm') if contact.part.endswith('_hand') else
                                  ('thigh', 'shin') if contact.part.endswith('_foot') else ())}
    endpoint = {key: value for key, value in controls.items() if key in LIMITS
                and ('_target_' not in key or key in explicit)
                and (not any('_' + part + '_' in key for part in ('arm', 'forearm', 'thigh', 'shin'))
                     or key in explicit or any(key.startswith(chain + '_') for chain in solved_chains))}
    for key, value in endpoint.items():
        low, high = LIMITS[key]
        if low - 1e-4 <= value <= high + 1e-4:
            endpoint[key] = min(high, max(low, value))
    return serialize_pose(validate_pose(PosePlan(tuple(sorted(endpoint.items())), final.contact,
                                                 plan.revision, plan.description)))


def build_action_frames(handle, plan, progress=lambda fraction: None, allow_experimental=False, *,
                        profile=None, continuations=(), endpoint_plan=None, compare_candidate=None,
                        retain_measurements=False, from_start=False, time_scale=1, object_review=None,
                        resolved_surfaces=None, support_height=None):
    """Commit only reviewed motion. One measured repair attempt; restore everything on failure."""
    typed = isinstance(plan, ExecutableMotion)
    if time_scale != 1 and (time_scale != 2 or not typed or plan.loop is not None
                           or plan.duration_s * plan.fps * time_scale + 1 > MAX_SAMPLES):
        fail('UNSUPPORTED_GOAL', 'Whole-motion timing exceeds the supported non-looping playback envelope')
    if endpoint_plan is not None and (not typed or not isinstance(endpoint_plan, ActionPlan)):
        fail('INVALID_PARAMETER', 'A measured endpoint projection needs a compiled action and its preview plan')
    endpoint_origin = handle.bones['Hips'].head.copy() if endpoint_plan is not None else None
    if type(continuations) is not tuple or continuations and (
            not typed or allow_experimental or not all(callable(continuation) for continuation in continuations)):
        fail('INVALID_PARAMETER', 'Measured continuations require a strict compiled action and trusted builders')
    if len(continuations) >= MAX_INSTANCES:
        fail('RESOURCE_LIMIT', 'Measured sequence has too many segments')
    object_pose = {}
    if not typed:
        validate_action(plan)
    rig, scene = handle.rig, handle.scene
    rig.animation_data_create()
    old_action = rig.animation_data.action
    old_slot = rig.animation_data.action_slot
    subframe, fps_base = scene.frame_subframe, scene.render.fps_base
    basis = {b.name: b.matrix_basis.copy() for b in rig.pose.bones}
    modes = {b.name: b.rotation_mode for b in rig.pose.bones}
    timeline = scene.frame_start, scene.frame_end, scene.frame_current, scene.render.fps
    camera = (scene.camera.matrix_world.copy() if scene.camera else None)
    action = None
    try:
        if from_start:
            scene.frame_set(scene.frame_start)
        if typed:
            adapter = FragmentAdapter(handle, plan, profile, resolved_surfaces=resolved_surfaces,
                                      support_height=support_height)
            if adapter.moves_root or continuations:
                object_pose = {name: tuple(getattr(rig, name))
                               for name in ('location', 'scale', 'rotation_quaternion',
                                            'rotation_euler', 'rotation_axis_angle')}
                object_pose['rotation_mode'] = rig.rotation_mode
        action, samples, report, source_map = yield from bake_candidate_frames(
            handle, plan, False, lambda f: progress(f * .5), profile, continuations, time_scale,
            resolved_surfaces, support_height)
        before = report.to_dict()
        repaired = False
        if not typed and not report.passed and all(i.kind == 'floor_penetration' for i in report.issues):
            rig.animation_data.action = None
            bpy.data.actions.remove(action)
            action = None
            action, samples, report, _ = yield from bake_candidate_frames(
                handle, plan, True, lambda f: progress(.5 + f * .5))
            repaired = report.metrics['floor_penetration_m'] < before['metrics']['floor_penetration_m']
        if object_review is not None:
            from .object_collision import BlenderCollisionReview
            if type(object_review) is not BlenderCollisionReview:
                fail('INVALID_PARAMETER', 'Prop review requires a versioned Blender collision review')
            baked_supports = None
            if object_review.measured_contact is not None:
                if not typed:
                    fail('INVALID_PARAMETER', 'Measured prop support requires compiled contact samples')

                def baked_supports(frame):
                    return object_review.contacts_for(samples[frame - 1]['snapshot'])

                anchor = object_review.measured_contact[0]
                gaps = [(row['frame'], row['semantic_details']['support_skin_gaps_m'][anchor])
                        for row in samples if object_review.contacts_for(row['snapshot'])]
                if not gaps:
                    fail('ENTRY_MISMATCH', 'The motion did not acquire the requested object support')
                frame, gap = max(gaps, key=lambda row: row[1])
                report.metrics['prop_support_max_gap_m'] = gap
                if gap > .003:
                    report.issues.append(MotionIssue('object_support_gap', frame, anchor, gap, .003, ''))

            collisions = yield from object_review.frames(handle, len(samples), plan.fps, baked_supports=baked_supports)
            report.metrics['prop_collision_coverage'] = asdict(collisions.coverage)
            report.metrics['prop_collision_status'] = collisions.status
            report.metrics['prop_collision_issue_count'] = collisions.issue_count
            report.issues.extend(PropMotionIssue(
                'object_collision' if issue.classification == 'definite' else issue.kind,
                round(issue.interval_s[0] * plan.fps) + 1, issue.avatar_part, issue.penetration_m,
                object_review.policy.contact_tolerance_m if issue.penetration_m is not None else None,
                object_id=issue.object_id, object_version=issue.object_version, proxy_id=issue.proxy_id,
                interval_s=issue.interval_s, method=issue.method, classification=issue.classification,
                clearance_m=issue.clearance_m) for issue in collisions.issues)
            if collisions.resource_limited:
                error = PlanError('Prop collision review exceeded its resource limit. Previous animation kept.')
                error.review = report.to_dict()
                raise error
        if not report.passed and not allow_experimental:
            issue = report.issues[0]
            error = PlanError(f'Motion review failed at frame {issue.frame}: {issue.kind.replace("_", " ")} '
                              f'({issue.body_part}). Previous animation kept.')
            error.review = report.to_dict()
            raise error
        comparison = compare_candidate(samples) if compare_candidate is not None else None
        scene.render.fps = plan.fps
        if typed: scene.render.fps_base = 1
        scene.frame_start, scene.frame_end = 1, len(samples)
        if typed:
            loop_seams = []
            if plan.loop is not None:
                from ..movement_library.patterns import verify_translation_loop
                cycle_duration = plan.duration_s / plan.loop.repetitions
                cycle_frames = round(cycle_duration * plan.fps)
                for start in range(0, len(samples) - 1, cycle_frames):
                    finish = start + cycle_frames
                    origin = samples[start]['snapshot'].captured_time_s
                    seam = tuple(replace(samples[index]['snapshot'],
                                         captured_time_s=samples[index]['snapshot'].captured_time_s - origin)
                                 for index in (start, start + 1, finish - 1, finish))
                    _, metrics = verify_translation_loop(plan, plan.loop, profile, *seam,
                                                         cycle_duration_s=cycle_duration)
                    loop_seams.append(metrics)
            frame_transition(handle, PosePlan(), [1, len(samples)//2+1, len(samples)])
            endpoint = None
            if endpoint_plan is not None:
                scene.frame_set(scene.frame_end)
                values = measured_controls(handle, endpoint_plan.final_pose.values, endpoint_origin)
                endpoint = _resolved_endpoint(endpoint_plan, values)
            scene.frame_set(1)
            progress(1)
            result = {'frames':len(samples), 'action':action.name, 'review':report.to_dict(),
                      'before_repair':before, 'repaired':False, 'experimental':not report.passed,
                      'ending_state':to_dict(samples[-1]['snapshot']),
                      'samples':[s['semantic_details'] for s in samples],
                      'source_map':[to_dict(s) for s in source_map]}
            if comparison is not None:
                result['comparison'] = comparison
            if retain_measurements:
                result['measurements'] = tuple(s['snapshot'] for s in samples)
                result['action_uid'] = action.session_uid
            if endpoint is not None:
                result['ending_pose'] = endpoint
            if plan.loop is not None:
                result.update(loop=to_dict(plan.loop), loop_seams=loop_seams)
            if object_review is not None and object_review.publish_candidate and report.passed:
                object_review.publish(scene)
            if report.passed and not allow_experimental and old_action and old_action.users == 0:
                bpy.data.actions.remove(old_action)
            return result
        camera_frames = sorted({1, len(samples)} | {min(len(samples), round(t * plan.fps) + 1)
                               for _, start, end in schedule(plan) for t in (start, (start + end) / 2, end)})
        frame_transition(handle, plan.final_pose, camera_frames)
        scene.frame_set(1)
        progress(1)
        ending_pose = _resolved_endpoint(plan, dict(samples[-1]['controls']))
        if object_review is not None and object_review.publish_candidate and report.passed:
            object_review.publish(scene)
        if report.passed and not allow_experimental and old_action and old_action.users == 0:
            bpy.data.actions.remove(old_action)
        return {'frames': len(samples), 'action': action.name, 'review': report.to_dict(),
                'before_repair': before, 'repaired': repaired, 'stages': len(plan.stages),
                'experimental': not report.passed, 'ending_pose': ending_pose}
    except BaseException:
        rig.animation_data.action = old_action
        if old_slot is not None: rig.animation_data.action_slot = old_slot
        if action and action.name in bpy.data.actions:
            bpy.data.actions.remove(action)
        scene.frame_start, scene.frame_end, frame, scene.render.fps = timeline
        if camera is not None:
            scene.camera.matrix_world = camera
        scene.render.fps_base = fps_base
        scene.frame_set(frame, subframe=subframe)
        if not from_start:
            for name, value in object_pose.items():
                setattr(rig, name, value)
        for bone in rig.pose.bones:
            bone.rotation_mode = modes[bone.name]
            bone.matrix_basis = basis[bone.name]
        bpy.context.view_layer.update()
        if object_review is not None:
            from .object_collision import BlenderCollisionReview
            if type(object_review) is BlenderCollisionReview:
                object_review.discard()
        raise


def build_action(handle, plan, progress=lambda fraction: None, allow_experimental=False, *,
                 profile=None, continuations=(), object_review=None):
    iterator = build_action_frames(handle, plan, progress, allow_experimental,
                                   profile=profile, continuations=continuations, object_review=object_review)
    try:
        while True:
            next(iterator)
    except StopIteration as completed:
        return completed.value
