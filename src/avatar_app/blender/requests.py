"""Bind validated foundation selections to a measured Blender entry."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date

from ..models import PlanError
from ..motion import ActionPlan, action_from_pose
from ..movement_library import contracts as c
from ..movement_library.compiler import compile_recipe
from ..movement_library.composer import compose_recipe
from ..movement_library.edits import compare_motion, compile_edit
from ..movement_library.joints import catalog_for_profile
from ..movement_library.recipes import (
    compile_lie_sequence, compile_run_sequence, compile_walk_sequence, foundation_recipe,
)
from ..planning.presets import FoundationRequest, FoundationSelection
from ..planning.action_interpreter import PlannedRecipe, RecipeContext, recipe_operation
from ..planning.routes import select_common_foundation
from ..pose import PosePlan
from .foot_mechanics import calibrate_feet
from .interactions import ObjectSupportBinding, head_turn_angle, head_turn_instance
from .motion import build_action_frames
from .rig_profile import calibrate_joint_frames, capture_floor_entry
from .support_mechanics import calibrate_support


@dataclass(frozen=True)
class BoundFoundation:
    motion: c.ExecutableMotion
    profile: c.AvatarProfile
    continuations: tuple[Callable[[c.MotionStateSnapshot], c.ExecutableMotion], ...]
    endpoint_plan: ActionPlan | None = None
    source: PlannedRecipe | None = None


@dataclass(frozen=True)
class RecipePlayback:
    segments: tuple[PlannedRecipe, ...]
    measurements: tuple[c.MotionStateSnapshot, ...]
    action: str
    action_uid: int
    previous_revision: int | None
    comparison: dict | None
    object_support: ObjectSupportBinding | None = None


@dataclass(frozen=True)
class RecipeChange:
    segments: tuple[PlannedRecipe, ...]
    base: RecipePlayback
    affected: frozenset[str] = frozenset()
    controls: frozenset[str] = frozenset()
    matched_frame_stride: int = 1


def capture_recipe_context(handle, text, current, *, approximate=False, playback=None):
    """Capture plain rig data before dispatching the planner to a worker."""
    operation = recipe_operation(text, playback is not None)
    if operation in ('edit', 'append'):
        if playback is None:
            c.fail('UNSUPPORTED_GOAL', 'Generate a measured recipe before appending movement')
        ensure_playback(handle, playback, current)
        base = playback.segments[-1]
        entry = playback.measurements[-1] if operation == 'append' else base.motion.entry_snapshot
        return RecipeContext(base.profile, replace(entry, revision=current.revision + 1),
                             tuple(handle.surfaces), catalog_for_profile(base.profile), base.resolved)
    if not approximate and select_common_foundation(text) is not None:
        return None
    if text.strip().lower().rstrip('.!') in ('neutral', 'neutral pose', 'reset pose', 'stand normally'):
        return None
    base = calibrate_joint_frames(handle, recorded_at=date.today().isoformat(), include_head_aim=True)
    revision = current.revision + 1 if current else 0
    try:
        profile = calibrate_support(handle, calibrate_feet(handle, base))
        entry = capture_floor_entry(handle, profile, revision=revision)
    except c.MotionContractError as exc:
        if exc.code != 'MISSING_CAPABILITY':
            raise
        profile = base
        entry = capture_floor_entry(handle, profile, revision=revision)
    return RecipeContext(profile, entry, tuple(handle.surfaces), catalog_for_profile(profile))


def ensure_playback(handle, playback, current):
    animation = handle.rig.animation_data
    action = animation.action if animation else None
    if (current is None or playback.segments[-1].revision != current.revision
            or action is None or action.session_uid != playback.action_uid):
        c.fail('STALE_REVISION', 'The reviewed playback changed. Submit the request again.')
    if playback.object_support is not None:
        playback.object_support.verify(handle)


def plan_supported_gesture(handle, text, current, playback):
    if playback is None or playback.object_support is None:
        return None
    clause = text.strip().lower().rstrip('.!?').removeprefix('now ').removeprefix('append ')
    angle = head_turn_angle(clause)
    if angle is None:
        return None
    ensure_playback(handle, playback, current)
    profile = playback.segments[-1].profile
    entry = replace(playback.measurements[-1], revision=current.revision + 1)
    instance = head_turn_instance('request', angle)
    recipe = c.MotionRecipe('recipe.supported-head-turn', profile.avatar_id, profile.version,
                           entry.revision, 'append', (instance,), (), (), (), None,
                           (c.ClauseCoverage('request', clause, 'fulfilled', (instance.instance_id,)),))
    surfaces = tuple(handle.surfaces)
    catalog = catalog_for_profile(profile)
    resolved = compose_recipe(recipe, entry, profile, surfaces, catalog)
    motion = compile_recipe(resolved, entry, profile, surfaces=surfaces, catalog=catalog)
    return PlannedRecipe(resolved, motion, profile, 'grounded')


def prepare_preview_request(handle, candidate, current, playback=None):
    """Bind reviewed public recipes from the app's initial standing result."""
    if isinstance(candidate, c.RecipePatch):
        if playback is None:
            c.fail('STALE_REVISION', 'The result being edited is no longer available')
        ensure_playback(handle, playback, current)
        base = playback.segments[-1]
        frames = base.duration * base.motion.fps
        if candidate.time_scale_v1 is not None and (len(playback.segments) != 1 or base.time_scale != 1
                                                     or abs(frames - round(frames)) > 1e-7):
            c.fail('UNSUPPORTED_GOAL', 'Whole-motion timing requires one unscaled, frame-aligned recipe')
        resolved, motion, affected, controls = compile_edit(base.resolved, base.motion, candidate,
            base.profile, tuple(handle.surfaces), catalog_for_profile(base.profile))
        revised = replace(base, resolved=resolved, motion=motion,
                          time_scale=candidate.time_scale_v1 or base.time_scale)
        return RecipeChange((*playback.segments[:-1], revised), playback, affected, controls,
                            candidate.time_scale_v1 or 1), revised.revision
    if isinstance(candidate, PlannedRecipe):
        if candidate.resolved.recipe.operation == 'append':
            if playback is None:
                c.fail('STALE_REVISION', 'The result being extended is no longer available')
            ensure_playback(handle, playback, current)
            entry = replace(playback.measurements[-1], revision=current.revision + 1)
            if entry != candidate.motion.entry_snapshot:
                c.fail('STALE_REVISION', 'The measured endpoint changed during planning')
            return RecipeChange((*playback.segments, candidate), playback), candidate.revision
        entry = capture_floor_entry(handle, candidate.profile, revision=candidate.revision)
        if entry != candidate.motion.entry_snapshot:
            c.fail('STALE_REVISION', 'The avatar pose changed during local planning. Submit again.')
        return candidate, candidate.revision
    if not isinstance(candidate, FoundationRequest):
        return candidate, None
    name = candidate.selection.name
    if name not in ('wave', 'sit_seat') or not isinstance(current, PosePlan) or current.values:
        return candidate.plan, None
    if name == 'sit_seat' and not any(surface.name == 'seat' and .35 <= round(surface.height, 6) <= .55
                                      for surface in handle.surfaces):
        return candidate.plan, None
    revision = candidate.plan.revision
    try:
        profile = calibrate_feet(handle, calibrate_joint_frames(
            handle, recorded_at=date.today().isoformat(), include_head_aim=True))
        if name == 'sit_seat':
            profile = calibrate_support(handle, profile)
        bound = bind_foundation(handle, candidate.selection, profile, revision=revision)
        if name == 'sit_seat':
            bound = replace(bound, endpoint_plan=candidate.plan)
        return bound, revision
    except c.MotionContractError as exc:
        if exc.code not in ('MISSING_CAPABILITY', 'ENTRY_MISMATCH'):
            raise
        return candidate.plan, None


def bind_foundation(handle, selection, profile, *, revision, entry=None):
    """Compile on the Blender thread against current geometry and measured state."""
    if not isinstance(selection, FoundationSelection):
        raise PlanError('A recipe needs a validated foundation selection.')
    if entry is None:
        entry = capture_floor_entry(handle, profile, revision=revision)
    if entry.revision != revision:
        c.fail('STALE_REVISION', 'The measured entry belongs to a previous result')
    surfaces = tuple(handle.surfaces)
    options = dict(selection.options)
    if selection.tempo != 1. and selection.name != 'wave':
        c.fail('UNSUPPORTED_GOAL', 'This recipe has not been validated at a different speed')
    if selection.name in ('walk', 'run'):
        preset_height = (handle.rig.matrix_world.to_3x3() @ (handle.up * handle.height)).length
        if selection.name == 'walk':
            motion, following = compile_walk_sequence(entry, profile, surfaces, preset_height_m=preset_height,
                                                      arm_motion=True, **options)
        else:
            motion, following = compile_run_sequence(entry, profile, surfaces, preset_height_m=preset_height,
                                                     **options)
    elif selection.name == 'lie':
        motion, following = compile_lie_sequence(entry, profile, surfaces, floor_sit_arms=True)
    else:
        options.update(tempo=selection.tempo if selection.name == 'wave' else None,
                       compact_jump=selection.name == 'jump',
                       floor_sit_arms=selection.name == 'sit_floor',
                       chair_descent=selection.name == 'sit_seat')
        recipe = foundation_recipe(selection.name, entry, profile, **options)
        catalog = catalog_for_profile(profile)
        resolved = compose_recipe(recipe, entry, profile, surfaces, catalog)
        motion = compile_recipe(resolved, entry, profile, surfaces=surfaces, catalog=catalog)
        following = ()
    source = PlannedRecipe(resolved, motion, profile, 'grounded') if selection.name in ('wave', 'sit_seat') else None
    return BoundFoundation(motion, profile, following, source=source)


def recipe_playback(prepared, result):
    previous_revision = None
    object_support = result.get('interaction_binding')
    if isinstance(prepared, RecipeChange):
        segments = result['recipe_segments']
        previous_revision = prepared.base.segments[-1].revision
        object_support = prepared.base.object_support
    elif isinstance(prepared, PlannedRecipe):
        segments = (prepared,)
    elif isinstance(prepared, BoundFoundation) and prepared.source is not None:
        segments = (prepared.source,)
    else:
        return None
    return RecipePlayback(segments, result['measurements'], result['action'], result['action_uid'],
                          previous_revision, result.get('comparison'), object_support)


def request_frames(handle, candidate, progress=lambda fraction: None, *, approximate=False, revision=None,
                   cancelled=lambda: False):
    """Share the synchronous and modal bake entry for existing plans and bound recipes."""
    if isinstance(candidate, RecipeChange):
        first, *following = candidate.segments
        last = candidate.segments[-1]
        if revision != last.revision or approximate:
            c.fail('STALE_REVISION', 'Recipe changes require the current revision and strict review')

        def verify(measured):
            before = candidate.base.measurements
            after = tuple(row['snapshot'] for row in measured[::candidate.matched_frame_stride])
            if not candidate.affected:
                if len(after) <= len(before):
                    c.fail('ENTRY_MISMATCH', 'The appended recipe did not extend the existing timeline')
                return compare_motion(before, after[:len(before)], first.profile)
            origin = round(last.motion.entry_snapshot.captured_time_s * last.motion.fps)
            if origin:
                compare_motion(before[:origin], after[:origin], first.profile)
            return compare_motion(before, after, first.profile, candidate.controls, start=origin)

        rebound = [first]

        def continuation(segment):
            def bind(measured):
                entry = replace(measured, revision=segment.revision)
                compare_motion((segment.motion.entry_snapshot,), (entry,), segment.profile)
                surfaces = tuple(handle.surfaces)
                catalog = catalog_for_profile(segment.profile)
                resolved = compose_recipe(segment.resolved.recipe, entry, segment.profile, surfaces, catalog)
                motion = compile_recipe(resolved, entry, segment.profile, surfaces=surfaces, catalog=catalog)
                if segment.motion.recipe_surfaces_v1 != motion.recipe_surfaces_v1:
                    c.fail('STALE_REVISION', 'The continuation support geometry changed')
                rebound.append(replace(segment, resolved=resolved, motion=motion))
                return motion
            return bind

        def bake_change():
            binding = candidate.base.object_support
            reviewer = binding.reviewer(handle, binding.verify(handle), cancelled) if binding else None
            result = yield from build_action_frames(handle, first.motion, progress, profile=first.profile,
                continuations=tuple(map(continuation, following)), compare_candidate=verify,
                retain_measurements=True, from_start=True, time_scale=first.time_scale, object_review=reviewer,
                support_height=reviewer.part_labels.height if reviewer else None)
            result['recipe_segments'] = tuple(rebound)
            return result

        return bake_change()
    if isinstance(candidate, PlannedRecipe):
        if revision != candidate.revision:
            c.fail('STALE_REVISION', 'The planned recipe belongs to a previous result')
        # A semantic approximation must still pass the ordinary motion checks.
        return build_action_frames(handle, candidate.motion, progress, profile=candidate.profile,
                                   retain_measurements=True, time_scale=candidate.time_scale)
    if isinstance(candidate, BoundFoundation):
        if revision != candidate.motion.entry_snapshot.revision:
            c.fail('STALE_REVISION', 'The bound recipe belongs to a previous result')
        if approximate:
            c.fail('UNSUPPORTED_GOAL', 'Bound recipes require strict motion review')
        return build_action_frames(handle, candidate.motion, progress, profile=candidate.profile,
                                   continuations=candidate.continuations, endpoint_plan=candidate.endpoint_plan,
                                   retain_measurements=candidate.source is not None)
    plan = candidate if isinstance(candidate, ActionPlan) else action_from_pose(candidate)
    return build_action_frames(handle, plan, progress, allow_experimental=approximate)


def bake_request(handle, candidate, progress=lambda fraction: None, *, approximate=False, revision=None):
    builder = request_frames(handle, candidate, progress, approximate=approximate, revision=revision)
    try:
        while True:
            next(builder)
    except StopIteration as completed:
        return completed.value
