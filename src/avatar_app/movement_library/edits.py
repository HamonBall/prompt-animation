"""Compile an isolated recipe edit and check its measured preservation."""

from dataclasses import replace
import math

from . import contracts as c
from .compiler import compile_recipe, supporting_chains, value_error
from .composer import compose_recipe
from .registry import apply_recipe_patch


def compile_edit(base, motion, patch, profile, surfaces, catalog):
    recipe, affected = apply_recipe_patch(base.recipe, patch, base.recipe.base_revision,
                                          profile=profile, catalog=catalog)
    if base.recipe.operation == 'append':
        recipe = replace(recipe, operation='append')
    entry = replace(motion.entry_snapshot, revision=recipe.base_revision)
    resolved = compose_recipe(recipe, entry, profile, surfaces, catalog)
    if patch.step_window_v1 is not None:
        window = patch.step_window_v1
        intervals = {item.instance_id: item.interval for item in resolved.scheduled_instances}
        pattern = next(item for item in resolved.recipe.instances if item.instance_id == window.step_pattern_id)
        count = next(param.value for param in pattern.parameters if param.name == 'count')
        steps, gesture = intervals[window.step_pattern_id], intervals[window.instance_id]
        step_end = steps.start_s + (steps.end_s - steps.start_s) * window.step_number / count
        if gesture.end_s > step_end + 1e-8:
            c.fail('CONSTRAINT_CONFLICT', 'The gesture is longer than the requested step window')
    if tuple(item for item in base.scheduled_instances if item.instance_id not in affected) != tuple(
            item for item in resolved.scheduled_instances if item.instance_id not in affected):
        c.fail('CONSTRAINT_CONFLICT', 'The edit would move an unrelated phase in time')
    revised = compile_recipe(resolved, entry, profile, surfaces=surfaces, catalog=catalog)
    if motion.recipe_surfaces_v1 != revised.recipe_surfaces_v1:
        c.fail('STALE_REVISION', 'The support geometry changed since the recipe was reviewed')
    if patch.time_scale_v1 is not None:
        return resolved, revised, affected, frozenset()
    hard_ids = {goal.goal_id for goal in recipe.hard_goals}

    def protected_goals(executable):
        scoped = {row.output_id for row in executable.source_map if set(row.source_instance_ids) <= affected}
        return tuple(goal for goal in executable.goal_checks
                     if goal.goal_id in hard_ids or goal.goal_id not in scoped)

    if protected_goals(motion) != protected_goals(revised):
        c.fail('CONSTRAINT_CONFLICT', 'The edit would move or change a protected goal')

    def protected_tracks(executable):
        return tuple(track for track in executable.tracks
                     if not set(track.source_instance_ids) <= affected)

    if protected_tracks(motion) != protected_tracks(revised):
        c.fail('CONSTRAINT_CONFLICT', 'The edit would change an unrelated compiled track')
    old_tracks = {track for track in motion.tracks if set(track.source_instance_ids) <= affected}
    new_tracks = {track for track in revised.tracks if set(track.source_instance_ids) <= affected}
    controls = frozenset(track.control_id for track in old_tracks ^ new_tracks)
    if not controls:
        c.fail('UNSUPPORTED_GOAL', 'The edited parameter does not change compiled playback')
    return resolved, revised, affected, controls


def compare_motion(before, after, profile, changed_controls=(), *, start=0):
    """Protect solved controls, root travel and planted anchors at matched frames."""
    controls = {control.id: control for control in profile.controls}
    changed_chains = {controls[key].chain for key in changed_controls}
    parents = {joint.semantic_id: joint.parent_id for joint in profile.rest_to_semantic_mappings}
    dependent = set(changed_chains)
    for chain in parents:
        parent = parents[chain]
        while parent is not None:
            if parent in changed_chains:
                dependent.add(chain)
                break
            parent = parents[parent]
    affected = set(changed_controls)
    for side in ('left', 'right'):
        endpoints = {side + '.hand.position', side + '.hand.torso_position'}
        if endpoints & affected:
            affected.update(endpoints)
    for spec in controls.values():
        # A wrist's articulation cannot exempt the wrist's position or the elbow.
        parent = parents.get(spec.chain)
        if parent in dependent or (spec.chain in changed_chains and spec.unit != 'metre'):
            affected.add(spec.id)
    # Changing the elbow plane about a stationary wrist necessarily rotates
    # the upper arm. Its endpoint and all other chains still have to match.
    fixed_wrists = {key.split('.')[0] for key in changed_controls if key.endswith('.elbow.plane')}
    for side in fixed_wrists:
        affected.difference_update(key for key in controls if key.startswith(side + '.hand.')
                                   and key not in changed_controls)
    supports = set(supporting_chains(changed_controls)) | {side + '.upper_arm' for side in fixed_wrists}

    def active_anchors(state):
        return {anchor.anchor_id: anchor for anchor in state.contact_anchors
                if anchor.anchor_id in state.active_contacts}

    maxima = {'degrees': 0., 'metres': 0., 'unitless': 0.}
    support_degrees = {}
    root_metres = root_degrees = anchor_metres = 0.
    for index in range(start, max(len(before), len(after))):
        old = before[min(index, len(before) - 1)]
        new = after[min(index, len(after) - 1)]
        old_controls = {value.control_id: value for value in old.measured_controls}
        new_controls = {value.control_id: value for value in new.measured_controls}
        if old_controls.keys() != new_controls.keys() or old.active_contacts != new.active_contacts:
            c.fail('CONSTRAINT_CONFLICT', f'Correction changed measured channels or support at frame {index + 1}')
        for key in old_controls.keys() - affected:
            spec = controls[key]
            angular = spec.unit == 'degree' or spec.value_shape == 'quaternion'
            units, tolerance = ('degrees', .5) if angular else (
                ('metres', .002) if spec.unit == 'metre' else ('unitless', .002))
            error = value_error(old_controls[key].value, new_controls[key].value, spec.value_shape)
            same_frame = old_controls[key].frame == new_controls[key].frame
            if spec.chain in supports and same_frame and error > tolerance:
                degrees = error if angular else (
                    math.degrees(2 * math.asin(min(1., error / 2))) if key.endswith('.direction') else None)
                if degrees is not None and degrees <= 90:
                    support_degrees[spec.chain] = max(degrees, support_degrees.get(spec.chain, 0.))
                    continue
            maxima[units] = max(maxima[units], error)
            if not same_frame or error > tolerance:
                c.fail('CONSTRAINT_CONFLICT', f'Correction moved unrelated {key} at frame {index + 1}',
                       control_id=key, details={'residual': error, 'tolerance': tolerance})
        old_anchors, new_anchors = active_anchors(old), active_anchors(new)
        if old_anchors.keys() != new_anchors.keys():
            c.fail('CONSTRAINT_CONFLICT', f'Correction changed planted anchors at frame {index + 1}')
        for key, anchor in old_anchors.items():
            updated = new_anchors[key]
            residual = value_error(anchor.position, updated.position, 'vector')
            anchor_metres = max(anchor_metres, residual)
            if (anchor.surface_id, anchor.frame) != (updated.surface_id, updated.frame) or residual > .002:
                c.fail('CONSTRAINT_CONFLICT', f'Correction moved a planted anchor at frame {index + 1}')
        root_metres = max(root_metres, value_error(old.root_transform.position, new.root_transform.position, 'vector'))
        root_degrees = max(root_degrees, value_error(old.root_transform.orientation,
                                                    new.root_transform.orientation, 'quaternion'))
        if root_metres > .002 or root_degrees > .5:
            c.fail('CONSTRAINT_CONFLICT', f'Correction changed root travel at frame {index + 1}')
    return {'matched_frames': max(len(before), len(after)) - start, 'max_unrelated_residual': maxima,
            'root_metres': root_metres, 'root_degrees': root_degrees, 'anchor_metres': anchor_metres,
            'supporting_degrees': support_degrees}
