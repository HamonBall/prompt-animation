"""Bind supported object requests to measured motion on the Blender thread."""

from dataclasses import dataclass, replace
from datetime import date
import math
import re
from uuid import uuid4

from mathutils import Vector
import numpy as np

from .. import scene_contracts as props
from ..motion import Surface
from ..movement_library import contracts as c
from ..movement_library.compiler import compile_recipe
from ..movement_library.composer import compose_recipe
from ..movement_library.joints import catalog_for_profile
from ..movement_library.recipes import foundation_recipe
from ..movement_library.spatial import rotate
from ..planning.action_interpreter import PlannedRecipe, support_request_clauses
from ..planning.movements import sitting_plan
from ..planning.scene_requests import SceneRequestPlan, resolve_scene_requests
from .foot_mechanics import calibrate_feet
from .geometry import pose_meshes, rest_foot_rear, support_skin_height
from .motion import build_action_frames
from .object_collision import AcquiredSupport, BlenderCollisionReview, clip_half_spaces, prepare_collision_scene
from .objects import (commit_candidate_objects, discard_candidate_objects, scene_snapshot, update_objects,
                      verify_collision_snapshot)
from .rig_profile import calibrate_joint_frames, capture_floor_entry
from .support_mechanics import calibrate_support, support_part


@dataclass(frozen=True)
class ObjectRequest:
    scene_plan: SceneRequestPlan
    head_clause: tuple[str, str, int] | None = None


@dataclass(frozen=True)
class ObjectSupportBinding:
    support: props.SurfaceSpec
    solver_surface: Surface
    anchor: str
    side: str | None

    def verify(self, handle):
        snapshot = scene_snapshot(handle.scene)
        if self.solver_surface not in handle.surfaces or not any(
                self.support in props.describe_object(spec).surfaces
                for spec in snapshot.objects if spec.object_id == self.support.object_id
                and spec.version == self.support.object_version):
            c.fail('STALE_REVISION', 'The supported object changed. Generate the interaction again.')
        return snapshot

    def reviewer(self, handle, snapshot, cancelled, *, candidate=None, publish=False):
        support = self.support
        contact = AcquiredSupport(self.anchor + '.patch', support.surface_id, support.object_version, self.anchor)
        anchor_id = 'pelvis.support' if self.anchor == 'pelvis' else self.side + '.palm'
        skin = ContactSkin(handle, self.support, self.solver_surface, self.anchor, self.side, anchor_id)
        return BlenderCollisionReview(prepare_collision_scene(snapshot), candidate=candidate,
                                      part_labels=skin,
                                      cancelled=cancelled, publish_candidate=publish,
                                      measured_contact=(anchor_id, self.solver_surface.name, contact))


def head_turn_angle(clause):
    look = re.fullmatch(r'(?:look(?:ing)?|turn (?:your |the )?head)(?: to the)? (left|right)', clause, re.I)
    if look:
        return 25 if look[1].lower() == 'left' else -25
    return None


def head_turn_instance(clause_id, angle):
    return c.MovementInstance('head-turn', 'head.look', 1,
                              (c.ParameterValue('yaw', angle), c.ParameterValue('duration_s', 1.5)),
                              (clause_id,))


def plan_object_request(handle, text, context):
    clauses = support_request_clauses(text)
    if clauses is None:
        return None
    snapshot = scene_snapshot(handle.scene)
    selected = context.view_layer.objects.active
    selected_id = selected.get('avatar_prop_object_id') if selected and selected.select_get() else None
    if any(item.object_id == selected_id for item in snapshot.objects):
        snapshot = replace(snapshot, selected_object_id=selected_id)
    plan = resolve_scene_requests(clauses, snapshot, 'interaction.' + uuid4().hex)
    interactions = [item for item in plan.requests if item.intent == 'interaction']
    if len(interactions) > 1 or any(item.kind not in ('chair', 'table') for item in plan.requests):
        c.fail('UNSUPPORTED_GOAL', 'Use one chair or table support per request')
    assigned = {item.clause_id for item in plan.requests}
    remaining = [(key, clause) for key, clause in clauses.items() if key not in assigned]
    head = None
    if remaining:
        key, clause = remaining[0]
        angle = head_turn_angle(clause)
        if len(remaining) != 1 or not interactions or angle is None:
            c.fail('UNSUPPORTED_GOAL', 'Use a supported chair sit or hand-on-table request')
        if interactions[0].kind == 'chair':
            c.fail('UNSUPPORTED_GOAL', 'Sit on the chair first, then request the seated head turn')
        head = (key, clause, angle)
    return ObjectRequest(plan, head)


def _chair_placement(handle, spec):
    forward = (handle.rig.matrix_world.to_3x3() @ handle.forward).normalized()
    origin = handle.rig.matrix_world @ handle.bones['Hips'].bone.head_local
    rear = rest_foot_rear(handle, origin, forward)
    depth = spec.dimensions[1]
    distance = max(.32, -rear + depth / 2 + .035) if math.isfinite(rear) else .34
    center = origin - forward * distance
    yaw = math.atan2(-forward.x, forward.y)
    return props.Placement((center.x, center.y, 0), (math.cos(yaw / 2), 0, 0, math.sin(yaw / 2)))


def _patch(handle, plan):
    patch = plan.patch
    if patch.base_revision != scene_snapshot(handle.scene).revision:
        c.fail('STALE_REVISION', 'The object changed during interpretation. Submit the request again.')
    additions = []
    for spec in patch.add:
        if spec.kind == 'chair':
            spec = replace(spec, placement=_chair_placement(handle, spec))
        elif spec.kind == 'table':
            palm = next((request.hand_side for request in plan.requests if request.kind == 'table'
                         and request.intent == 'interaction'), 'right')
            matrix = handle.rig.matrix_world
            shoulder = matrix @ handle.bones[palm.title() + 'Arm'].head
            outward = (matrix.to_3x3() @ handle.right).normalized() * (1 if palm == 'right' else -1)
            forward = (matrix.to_3x3() @ handle.forward).normalized()
            width, depth, _ = spec.dimensions
            center = shoulder + outward * (width / 2 + .09) + forward * (depth / 2 + .08)
            yaw = math.atan2(-forward.x, forward.y)
            placement = props.Placement((center.x, center.y, 0), (math.cos(yaw / 2), 0, 0, math.sin(yaw / 2)))
            spec = replace(spec, placement=placement, dimensions=(width, depth, max(.1, shoulder.z - .23)))
        additions.append(spec)
    return replace(patch, add=tuple(additions))


class ContactSkin:
    """Use the same anatomical patch for geometric contact and collision review."""

    def __init__(self, handle, support, solver_surface, anchor, side, anchor_id):
        self.support = support
        self.solver_surface = solver_surface
        self.anchor_id = anchor_id
        self.patch = anchor + '.patch'
        self.axes = np.asarray([rotate(support.placement.orientation, axis)
                                for axis in ((1, 0, 0), (0, 1, 0), (0, 0, 1))])
        self.normals = np.asarray(((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0)))
        self.half_size = np.asarray(support.size) / 2
        self.offsets = np.repeat(self.half_size, 2)
        pelvis = anchor == 'pelvis'
        names = ('Hips', 'LeftUpLeg', 'RightUpLeg') if pelvis else (side.title() + 'Hand',)
        accepted = {handle.bones[name].name for name in names if name in handle.bones}
        center = handle.rig.matrix_world @ handle.bones[names[0]].bone.head_local
        radius = handle.height * (handle.rig.matrix_world.to_3x3() @ handle.up).length * (.20 if pelvis else .16)
        self.masks = {}
        self.triangles = {}
        for obj in handle.objects:
            if obj.type != 'MESH':
                continue
            groups = {g.index for g in obj.vertex_groups if g.name in accepted
                      or (not pelvis and any(g.name.startswith(name) for name in accepted))}
            mask = []
            for vertex in obj.data.vertices:
                strongest = max(vertex.groups, key=lambda group: group.weight, default=None)
                mask.append(strongest is not None and strongest.group in groups
                            and (obj.matrix_world @ vertex.co - center).length < radius)
            self.masks[obj.name] = tuple(mask)
            if any(mask):
                obj.data.calc_loop_triangles()
                self.triangles[obj.name] = np.asarray([tuple(triangle.vertices)
                    for triangle in obj.data.loop_triangles if all(mask[index] for index in triangle.vertices)],
                    dtype=np.intp).reshape(-1, 3)

    def __call__(self, obj, mesh):
        mask = self.masks[obj.name]
        if len(mask) != len(mesh.vertices):
            return ()
        return tuple(self.patch if all(mask[index] for index in triangle.vertices)
                     else 'body' for triangle in mesh.loop_triangles)

    def height(self, handle, anchor, surface, offset_xy):
        if anchor != self.anchor_id or surface != self.solver_surface:
            return support_skin_height(handle, support_part(anchor), surface, offset_xy)
        minimum = math.inf
        for obj, points in pose_meshes(handle):
            indices = self.triangles.get(obj.name)
            if indices is None or not len(indices) or len(points) != len(self.masks[obj.name]):
                continue
            triangles = (points[indices] + (*offset_xy, 0.) - self.support.placement.position) @ self.axes.T
            low, high = triangles.min(axis=1), triangles.max(axis=1)
            inside = np.all(np.abs(triangles[:, :, :2]) <= self.half_size, axis=2)
            if inside.any():
                minimum = min(minimum, float(triangles[:, :, 2][inside].min()))
            near = (np.all(low[:, :2] <= self.half_size, axis=1)
                    & np.all(high[:, :2] >= -self.half_size, axis=1))
            for triangle in triangles[near & ~inside.all(axis=1) & (low[:, 2] < minimum)]:
                clipped = clip_half_spaces(triangle, self.normals, self.offsets)
                if clipped is not None:
                    minimum = min(minimum, float(clipped[:, 2].min()))
        return minimum + self.support.placement.position[2]


def _palm_target(handle, side, surface):
    shoulder = handle.rig.matrix_world @ handle.bones[side.title() + 'Arm'].head
    # Leave room for the contact patch rather than aiming at the first edge.
    margins = tuple(extent / 2 - .075 for extent in surface.size)
    if min(margins) <= 0:
        c.fail('UNRESOLVED_SURFACE', 'The table top is too small for a hand support approach')
    position = tuple(center + max(-margin, min(margin, point - center))
                     for point, center, margin in zip(shoulder, surface.center, margins))
    return (*position, surface.height)


def _recipe(request, interaction, handle, profile, entry, surface):
    if interaction.kind == 'chair':
        recipe = foundation_recipe('sit_seat', entry, profile, chair_descent=True)
        descent, *arms = recipe.instances
        slow = interaction.clause.lower().endswith(' slowly')
        parameters = tuple(replace(param, value=3.5) if slow and param.name == 'approach_s' else param
                           for param in descent.parameters)
        descent = replace(descent, parameters=(*parameters, c.ParameterValue('phase_s', 2. if slow else 1.65)))
        recipe = replace(recipe, instances=(descent, *arms),
                         clause_coverage=(replace(recipe.clause_coverage[0], source_clause=interaction.clause),))
    else:
        target = _palm_target(handle, interaction.hand_side, surface)
        parameters = (('anchor', interaction.hand_side + '.palm'), ('surface', surface.name),
                      ('target', target), ('operation', 'acquire'), ('acquire_s', 2.), ('hold_s', .8))
        instance = c.MovementInstance('hand-support', 'support.acquire_release', 1,
                                      tuple(c.ParameterValue(*item) for item in parameters), ('request',))
        recipe = c.MotionRecipe('recipe.table-support', profile.avatar_id, profile.version, entry.revision,
                               'new', (instance,), (), (), (), None,
                               (c.ClauseCoverage('request', interaction.clause, 'fulfilled',
                                                 (instance.instance_id,)),))
    if request.head_clause is None:
        return recipe
    clause_id, clause, angle = request.head_clause
    head = head_turn_instance(clause_id, angle)
    return replace(recipe, instances=(*recipe.instances, head),
                   clause_coverage=(*recipe.clause_coverage,
                                    c.ClauseCoverage(clause_id, clause, 'fulfilled', (head.instance_id,))))


def interaction_frames(handle, request, current, progress, *, cancelled, approximate):
    plan = request.scene_plan
    interaction = next((item for item in plan.requests if item.intent == 'interaction'), None)
    if approximate:
        c.fail('UNSUPPORTED_GOAL', 'Object support requires a checked approach and full prop clearance')
    patch = _patch(handle, plan)
    candidate = update_objects(handle.scene, patch) if patch.add else None
    try:
        snapshot = candidate.snapshot if candidate else scene_snapshot(handle.scene)
        if candidate is None:
            verify_collision_snapshot(handle.scene, snapshot)
        if interaction is None:
            if cancelled():
                raise InterruptedError('Object edit cancelled')
            commit_candidate_objects(candidate)
            return {'scene_only': True}
        binding = next(item for item in plan.bindings if item.clause_id == interaction.clause_id)
        spec = next(item for item in snapshot.objects if item.object_id == binding.object_ref.object_id
                    and item.version == binding.object_ref.version)
        support = next(item for item in props.describe_object(spec).surfaces if item.surface_id == binding.surface_id)
        anchor = interaction.support_anchor
        surface = props.contact_surface(support, anchor, name='seat' if anchor == 'pelvis' else None)
        surfaces = (Surface(), surface)
        profile = calibrate_support(handle, calibrate_feet(handle, calibrate_joint_frames(
            handle, recorded_at=date.today().isoformat(), include_head_aim=True)))
        # Some imported rigs have wrists but lack an anatomical palm frame.
        unavailable = {side + '.hand.torso_orientation' for side in ('left', 'right')
                       if 'measure.' + side + '.hand.orientation' not in profile.capabilities}
        if unavailable:
            profile = replace(profile, controls=tuple(item for item in profile.controls if item.id not in unavailable),
                              capabilities=tuple(item for item in profile.capabilities
                                                 if item.removeprefix('measure.') not in unavailable))
        if anchor == 'palm' and f'measure.{interaction.hand_side}.palm.position' not in profile.capabilities:
            c.fail('MISSING_CAPABILITY', 'This avatar lacks the calibrated palm needed for table support')
        revision = current.revision + 1 if current else 0
        entry = capture_floor_entry(handle, profile, revision=revision)
        recipe = _recipe(request, interaction, handle, profile, entry, surface)
        catalog = catalog_for_profile(profile)
        resolved = compose_recipe(recipe, entry, profile, surfaces, catalog)
        motion = compile_recipe(resolved, entry, profile, surfaces=surfaces, catalog=catalog)
        object_binding = ObjectSupportBinding(support, surface, anchor, interaction.hand_side)
        reviewer = object_binding.reviewer(handle, snapshot, cancelled, candidate=candidate, publish=True)
        endpoint = replace(sitting_plan(surface.height, surface), revision=revision) if anchor == 'pelvis' else None
        time_scale = 2 if anchor == 'palm' else 1
        result = yield from build_action_frames(handle, motion, progress, profile=profile, endpoint_plan=endpoint,
                                               retain_measurements=True, object_review=reviewer, time_scale=time_scale,
                                               resolved_surfaces=surfaces, support_height=reviewer.part_labels.height)
        result.update(interaction_source=PlannedRecipe(resolved, motion, profile, 'grounded', time_scale),
                      interaction_surface=surface, interaction_object=binding.object_ref,
                      interaction_binding=object_binding)
        return result
    finally:
        if candidate is not None:
            discard_candidate_objects(candidate)
