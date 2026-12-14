"""Stage 11 contract, scheduling and matched-frame preservation checks."""

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from avatar_app.motion import Surface
from avatar_app.movement_library import contracts as c
from avatar_app.movement_library.compiler import compile_recipe
from avatar_app.movement_library.composer import compose_recipe
from avatar_app.movement_library.edits import compare_motion, compile_edit
from avatar_app.movement_library.registry import apply_recipe_patch
from avatar_app.planning.action_interpreter import RecipeContext, interpret_recipe
from test_recipe_composition import context, instance, recipe


class RecipeEditTests(unittest.TestCase):
    def setUp(self):
        self.profile, measured, self.catalog = context('demo', 'step-left')
        self.entry = replace(measured, revision=0)
        self.surfaces = (Surface(),)
        wave = instance(self.profile, self.catalog, 'wave', 'arm.wave_gesture', side='left', waves=1)
        look = instance(self.profile, self.catalog, 'look', 'head.look', yaw=12.)
        self.base = recipe(self.profile, self.entry, (wave, look))
        path = Path(__file__).parent / 'fixtures' / 'recipe_edits' / 'v1' / 'wave-side.json'
        self.patch = c.loads(c.RecipePatch, path.read_text())

    def apply(self, patch, revision=0):
        return apply_recipe_patch(self.base, patch, revision, profile=self.profile, catalog=self.catalog)

    def compile(self, base, patch):
        resolved = compose_recipe(base, self.entry, self.profile, self.surfaces, self.catalog)
        motion = compile_recipe(resolved, self.entry, self.profile, surfaces=self.surfaces, catalog=self.catalog)
        return compile_edit(resolved, motion, patch, self.profile, self.surfaces, self.catalog)

    def test_patch_round_trip_and_exact_preservation(self):
        self.assertEqual(self.patch, c.loads(c.RecipePatch, c.dumps(self.patch)))
        revised, affected = self.apply(self.patch)
        self.assertEqual(affected, {'wave'})
        self.assertEqual(revised.base_revision, 1)
        self.assertEqual(revised.operation, 'edit')
        self.assertEqual(replace(revised, instances=self.base.instances, operation='new', base_revision=0), self.base)
        self.assertIs(revised.instances[1], self.base.instances[1])
        self.assertEqual(dict((p.name, p.value) for p in revised.instances[0].parameters),
                         {'side': 'right', 'waves': 1, 'tempo': 1.})

    def test_compiler_retains_unrelated_phase(self):
        resolved, motion, affected, controls = self.compile(self.base, self.patch)
        self.assertEqual((resolved.recipe.base_revision, motion.entry_snapshot.revision), (1, 1))
        self.assertEqual(affected, {'wave'})
        self.assertTrue(controls)
        self.assertFalse(any(key.startswith('head.') for key in controls))

    def test_stale_unknown_and_noop_reject(self):
        variants = ((self.patch, 1, 'STALE_REVISION'),
                    (replace(self.patch, base_revision=1), 0, 'STALE_REVISION'),
                    (replace(self.patch, locked_goal_ids=('absent',)), 0, 'UNKNOWN_ID'),
                    (self.change('frame_end', 900), 0, 'INVALID_PARAMETER'),
                    (self.change('side', 'left'), 0, 'INVALID_PARAMETER'))
        for candidate, revision, error in variants:
            with self.subTest(candidate=candidate, revision=revision):
                with self.assertRaises(c.MotionContractError) as caught:
                    self.apply(candidate, revision)
                self.assertEqual(caught.exception.code, error)

    def change(self, name, value):
        return replace(self.patch, instance_changes=(c.InstancePatch('wave', (c.ParameterValue(name, value),)),))

    def test_reject_retiming_unrelated_dependent_phase(self):
        base = replace(self.base, relations=(c.Relation('link', 'after', 'wave', 'look', 0),))
        with self.assertRaisesRegex(c.MotionContractError, 'unrelated phase'):
            self.compile(base, self.change('tempo', 1.2))

    def test_measured_root_and_unrelated_trajectory_limits(self):
        self.assertEqual(compare_motion((self.entry,), (self.entry,), self.profile)['matched_frames'], 1)
        root = self.entry.root_transform
        moved = replace(self.entry, root_transform=replace(root, position=(root.position[0] + .003, *root.position[1:])))
        with self.assertRaisesRegex(c.MotionContractError, 'root travel'):
            compare_motion((self.entry,), (moved,), self.profile, {'left.wrist.flexion'})
        controls = tuple(replace(value, value=value.value + 1.) if value.control_id == 'head.pitch' else value
                         for value in self.entry.measured_controls)
        with self.assertRaisesRegex(c.MotionContractError, 'head.pitch'):
            compare_motion((self.entry,), (replace(self.entry, measured_controls=controls),),
                           self.profile, {'left.wrist.flexion'})

    def test_whole_slowdown_rejects_locked_goal(self):
        patch = c.RecipePatch(self.base.recipe_id, self.base.base_revision, (), (), time_scale_v1=2)
        self.assertEqual(patch, c.loads(c.RecipePatch, c.dumps(patch)))
        self.assertEqual(self.apply(patch)[1], {'look', 'wave'})
        pitch = next(value for value in self.entry.measured_controls if value.control_id == 'head.pitch')
        goal = c.GoalSpec('locked.pitch', 'look.clause', pitch, c.TimeInterval(0, .1), .5)
        self.base = replace(self.base, hard_goals=(goal,))
        with self.assertRaisesRegex(c.MotionContractError, 'locked goal'):
            self.apply(patch)

    def test_gesture_moves_to_second_step_without_touching_gait(self):
        step = instance(self.profile, self.catalog, 'steps', 'pattern.steps', lead='left',
                        count=2, distance_m=.06, clearance_m=.04)
        gesture = instance(self.profile, self.catalog, 'gesture', 'arm.raise', side='right', angle=15,
                           duration_s=1., hold_s=0.)
        base = recipe(self.profile, self.entry, (step, gesture))
        patch = c.RecipePatch(base.recipe_id, base.base_revision, (), (),
                              step_window_v1=c.StepWindowV1('gesture', 'steps', 2))
        self.assertEqual(patch, c.loads(c.RecipePatch, c.dumps(patch)))
        resolved, _, affected, _ = self.compile(base, patch)
        intervals = {item.instance_id: item.interval for item in resolved.scheduled_instances}
        self.assertEqual(affected, {'gesture'})
        self.assertEqual(resolved.recipe.instances, base.instances)
        self.assertAlmostEqual(intervals['gesture'].start_s, intervals['steps'].end_s / 2.)
        self.assertLessEqual(intervals['gesture'].end_s, intervals['steps'].end_s)

    def test_explicit_side_schema_preserves_tempo_and_count(self):
        resolved = compose_recipe(self.base, self.entry, self.profile, self.surfaces, self.catalog)
        planner = RecipeContext(self.profile, self.entry, self.surfaces, self.catalog, resolved)
        model = Mock()
        model.complete.return_value = json.dumps({'schema_version': 1, 'operation': 'edit', 'changes': [
            {'id': 'wave', 'parameters': {'side': 'right'}}]})
        patch, _ = interpret_recipe('Change only the wave to the right hand. Keep the tempo and count.',
                                    planner, model=model)
        self.assertEqual(patch, self.patch)
        schema = model.complete.call_args.args[1]
        properties = schema['properties']['changes']['items']['anyOf'][0]['properties']['parameters']['properties']
        self.assertEqual(properties, {'side': {'enum': ['right']}})
