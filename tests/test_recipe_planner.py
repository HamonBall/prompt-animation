import json
import unittest
from dataclasses import replace
from unittest.mock import Mock

from avatar_app.models import PlanError
from avatar_app.movement_library import contracts as c
from avatar_app.planning.action_interpreter import (
    RecipeContext, decode_recipe_selection, interpret_action, interpret_recipe,
)
from avatar_app.planning.routes import select_common_foundation
import test_movement_retrieval as fixtures


def selection(*instances, coverage=None, support='grounded', operation='new',
              relations=(), goals=(), changes=()):
    return {
        'schema_version': 1, 'operation': operation, 'support': support,
        'instances': instances, 'relations': relations, 'goals': goals, 'styles': [],
        'coverage': coverage if coverage is not None else [
            {'id': 'c1', 'status': 'fulfilled', 'instances': [row['id'] for row in instances],
             'explanation': ''},
        ],
        'changes': changes,
    }


def movement(instance_id, definition, clauses=('c1',), **parameters):
    return {'id': instance_id, 'movement': definition, 'version': 1,
            'parameters': parameters, 'clauses': clauses}


def proposal(*rows):
    return {'schema_version': 1, 'operation': 'new', 'selections': [
        {'movement': row['movement'], 'parameters': row['parameters'], 'clauses': row['clauses']} for row in rows
    ], 'omissions': []}


class RecipePlannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = fixtures.PlannerContextTests
        source.setUpClass()
        cls.context = RecipeContext(source.profile, source.entry, (fixtures.Surface(),),
                                    source.index._catalog, source.resolved)

    def interpret(self, text, *rows, approximate=False):
        model = Mock()
        model.complete.side_effect = [row if isinstance(row, str) else json.dumps(row) for row in rows]
        trace = {}
        result, explanation = interpret_recipe(text, self.context, model=model, trace=trace, approximate=approximate)
        return result, explanation, trace, model

    def test_valid_selection_compiles_and_single_call(self):
        row = selection(movement('nod', 'head.nod'))
        planned, _, trace, model = self.interpret('Nod your head', row)
        self.assertIsInstance(planned.motion, c.ExecutableMotion)
        self.assertEqual(planned.resolved.recipe.instances[0].definition_id, 'head.nod')
        self.assertEqual(model.complete.call_count, 1)
        self.assertIn('schema_version', model.complete.call_args.args[1]['properties'])
        self.assertEqual(len(trace['attempts']), 1)

    def test_retry_is_bounded_and_reports_reason(self):
        valid = selection(movement('nod', 'head.nod'))
        _, _, trace, model = self.interpret('Nod your head', '{bad json', valid)
        self.assertEqual(trace['attempts'][0]['error'], 'INVALID_SCHEMA')
        self.assertEqual(model.complete.call_count, 2)
        unknown = selection(movement('madeup', 'arm.teleport'))
        with self.assertRaisesRegex(PlanError, 'outside the checked selection'):
            self.interpret('Nod your head', unknown, unknown)

    def test_missing_clause_and_wrong_side(self):
        wrong = selection(movement('wave', 'arm.wave_gesture', side='right'))
        with self.assertRaisesRegex(PlanError, 'left hand'):
            self.interpret('Greet with your left hand', wrong, wrong)
        with self.assertRaisesRegex(PlanError, 'every explicit'):
            self.interpret('Wave, then nod', wrong, wrong)

    def test_model_cannot_inject_jump(self):
        row = selection(movement('wave', 'arm.wave_gesture', side='left'),
                        movement('jump', 'body.jump_once'), support='mixed')
        model = Mock()
        model.complete.return_value = json.dumps(row)
        with self.assertRaises(c.MotionContractError) as error:
            interpret_recipe('Greet using the left hand', self.context, model=model)
        self.assertIn(error.exception.code, {'UNKNOWN_ID', 'CONSTRAINT_CONFLICT'})
        self.assertEqual(model.complete.call_count, 2)

    def test_allowed_but_unrequested_jump_is_rejected(self):
        row = selection(movement('wave', 'arm.wave_gesture', side='left'),
                        movement('jump', 'body.jump_once'), support='mixed')
        # Allowing the ID simulates a broad retrieval page. The two movements
        # would conflict physically too, so require a conflict before baking.
        with self.assertRaises(c.MotionContractError) as error:
            decode_recipe_selection(json.dumps(row), self.context, {'c1': 'Greet with the left hand'},
                                    {'arm.wave_gesture', 'body.jump_once'}, ('new',))
        self.assertIn(error.exception.code, {'CONSTRAINT_CONFLICT', 'ENTRY_MISMATCH'})

    def test_scoped_edit_preserves_unrelated_recipe(self):
        row = selection(
            operation='edit', support='unchanged', changes=[{'id': 'gesture', 'parameters': {'duration_s': 2}}],
            coverage=[{'id': 'c1', 'status': 'fulfilled', 'instances': ['gesture'], 'explanation': ''}],
        )
        original = self.context.resolved.recipe
        patch, _, _, _ = self.interpret('Make only the gesture slower', row)
        self.assertIsInstance(patch, c.RecipePatch)
        self.assertEqual([change.instance_id for change in patch.instance_changes], ['gesture'])
        self.assertIs(self.context.resolved.recipe, original)
        row['changes'][0]['parameters'] = {'side': 'right'}
        with self.assertRaisesRegex(PlanError, 'timing correction'):
            self.interpret('Make only the gesture slower', row, row)

    def test_sequential_request_rejects_parallel_schedule(self):
        row = selection(movement('nod', 'head.nod'), movement('wave', 'arm.wave_gesture', clauses=('c2',)),
                        coverage=[
                            {'id': 'c1', 'status': 'fulfilled', 'instances': ['nod'], 'explanation': ''},
                            {'id': 'c2', 'status': 'fulfilled', 'instances': ['wave'], 'explanation': ''},
                        ])
        with self.assertRaisesRegex(PlanError, 'stated order'):
            self.interpret('Nod then wave', row, row)

    def test_compound_proposal_builds_order_and_clause_coverage(self):
        row = proposal(movement('nod', 'head.nod'), movement('wave', 'arm.wave_gesture',
                       clauses=('c2',), side='left', waves=2))
        planned, _, _, model = self.interpret('Nod, then wave twice with your left hand', row)
        properties = model.complete.call_args.args[1]['properties']
        self.assertEqual(set(properties), set(row))
        first, second = planned.resolved.scheduled_instances
        self.assertAlmostEqual(first.interval.end_s, second.interval.start_s)
        self.assertEqual([row.status for row in planned.resolved.recipe.clause_coverage], ['fulfilled', 'fulfilled'])

    def test_wave_tempo_uses_default_unless_requested(self):
        faster_than_default = selection(movement('wave', 'arm.wave_gesture', side='left', waves=2, tempo=1.15))
        with self.assertRaisesRegex(PlanError, 'default movement tempo'):
            self.interpret('Wave twice with your left hand', faster_than_default, faster_than_default)
        planned, _, _, _ = self.interpret('Wave twice slowly with your left hand', faster_than_default)
        instance, = planned.resolved.recipe.instances
        self.assertEqual({value.name: value.value for value in instance.parameters}['tempo'], 1.15)

    def test_unqualified_nod_cannot_hold_end_pose(self):
        held = selection(movement('nod', 'head.nod', return_policy='preserve_end'))
        returned = selection(movement('nod', 'head.nod', return_policy='return_to_entry'))
        result, _, trace, _ = self.interpret('Nod your head', held, returned)
        self.assertIn('return_policy=return_to_entry', trace['attempts'][0]['cause'])
        self.assertEqual(len(result.resolved.recipe.instances), 1)

    def test_metaphor_cannot_be_fulfilled_by_zero_motion(self):
        still = selection(movement('ripple', 'torso.wave', angle=0))
        with self.assertRaisesRegex(PlanError, 'no movement'):
            self.interpret('Ripple like a ribbon in the wind', still, still, approximate=True)

    def test_compact_edit_exposes_only_parameters_it_can_change(self):
        compact = {
            'schema_version': 1, 'operation': 'edit',
            'changes': [{'id': 'gesture', 'parameters': {'duration_s': 2}}],
        }
        patch, _, _, model = self.interpret('Make only the gesture slower', compact)
        properties = model.complete.call_args.args[1]['properties']
        self.assertEqual(set(properties), set(compact))
        self.assertEqual(patch.instance_changes[0].parameters[0].name, 'duration_s')
        for option in properties['changes']['items']['anyOf']:
            self.assertLessEqual(set(option['properties']['parameters']['properties']),
                                 {'duration_s', 'tempo', 'hold_s'})

    def test_standing_negation_is_verified_as_constraint(self):
        planned, _, _, _ = self.interpret('Keep standing and never lie down', proposal())
        first, constraint = planned.resolved.recipe.clause_coverage
        self.assertEqual(first.source_instance_ids, constraint.source_instance_ids)
        self.assertEqual(constraint.status, 'fulfilled')

    def test_grounded_hover_uses_measured_takeoff_mode(self):
        wrong = selection(movement('flight', 'root.hover', mode='airborne'), support='airborne')
        takeoff = selection(movement('flight', 'root.hover', mode='takeoff'), support='airborne',
                            coverage=[{'id': 'c1', 'status': 'approximated', 'instances': ['flight'],
                                       'explanation': 'Takeoff only. The swimming action is omitted.'}])
        planned, _, trace, _ = self.interpret('Fly like the fish swims', wrong, takeoff, approximate=True)
        self.assertIn('mode=takeoff', trace['attempts'][0]['cause'])
        self.assertTrue(any(track.control_id == 'object_root.position' for track in planned.motion.tracks))

    def test_proposal_discloses_takeoff_only(self):
        planned, message, _, _ = self.interpret('Fly like the fish swims',
            proposal(movement('hover', 'root.hover')), approximate=True)
        self.assertIn('cannot also animate the swimming stroke', message)
        self.assertEqual(planned.resolved.recipe.clause_coverage[0].status, 'approximated')

    def test_explicit_mixed_limb_bindings_survive_a_model_omission(self):
        planned, _, _, model = self.interpret(
            'Flex the left knee slightly while turning the right palm up.', proposal())
        properties = model.complete.call_args.args[1]['properties']
        self.assertEqual(properties['selections']['enum'], [[]])
        supported = {row.definition_id: {p.name: p.value for p in row.parameters}
                     for row in planned.resolved.recipe.instances}
        self.assertEqual((supported['knee.flex']['side'], supported['knee.flex']['angle']), ('left', 10.))
        self.assertEqual(supported['hand.orient']['side'], 'right')
        self.assertEqual([row.status for row in planned.resolved.recipe.clause_coverage],
                         ['fulfilled', 'fulfilled'])

    def test_upward_palm_needs_a_calibrated_reference(self):
        context = replace(self.context, profile=replace(self.context.profile,
            capabilities=tuple(capability for capability in self.context.profile.capabilities
                               if capability != 'reference.right.palm')))
        model = Mock()
        with self.assertRaises(c.MotionContractError) as failure:
            interpret_recipe('Bend your left knee a little while rotating your right palm upward.',
                             context, model=model)
        self.assertEqual(failure.exception.code, 'MISSING_CAPABILITY')
        model.complete.assert_not_called()

    def test_exact_counts_are_equivalent_and_extra_clause_is_kept(self):
        self.assertEqual(select_common_foundation('walk two steps'), select_common_foundation('walk 2 steps'))
        self.assertEqual(select_common_foundation('wave twice'), select_common_foundation('wave 2 times'))
        self.assertIsNone(select_common_foundation('wave twice then bow'))
        model = Mock()
        plan, _ = interpret_action('wave twice')
        self.assertIn('2 times', plan.description)
        model.complete.assert_not_called()

    def test_miss_explains_unavailable_motion(self):
        unsupported = selection(coverage=[
            {'id': 'c1', 'status': 'unsupported', 'instances': [], 'explanation': 'Unknown metaphor'},
        ])
        with self.assertRaisesRegex(PlanError, 'Unknown metaphor'):
            self.interpret('Time folds into amber', unsupported, unsupported)

    def test_flight_cannot_be_fulfilled_by_grounded_torso(self):
        grounded = selection(movement('torso', 'torso.wave'))
        with self.assertRaisesRegex(PlanError, 'airborne root'):
            self.interpret('Fly like the fish swims', grounded, grounded)

    def test_standing_and_negated_lying(self):
        coverage = [
            {'id': clause, 'status': 'fulfilled', 'instances': ['balance'], 'explanation': ''}
            for clause in ('c1', 'c2')
        ]
        row = selection(movement('balance', 'torso.lean', clauses=('c1', 'c2'), angle=0), coverage=coverage)
        planned, _, _, _ = self.interpret('Stay standing, do not lie down', row)
        self.assertEqual(planned.support, 'grounded')


if __name__ == '__main__':
    unittest.main()
