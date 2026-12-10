"""Deterministic variations from the Stage 10 regression test plan."""

import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch

from avatar_app.models import PlanError
from avatar_app.movement_library import contracts as c
from avatar_app.planning.action_interpreter import decode_recipe_selection, interpret_action, interpret_recipe
from avatar_app.planning.local_model import LocalModel
from avatar_app.planning.routes import select_common_foundation
import test_recipe_planner as fixtures
from test_recipe_planner import movement, proposal, selection


class Stage10RegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.RecipePlannerTests.setUpClass()
        cls.context = fixtures.RecipePlannerTests.context

    def interpret(self, prompt, reply, *, context=None, approximate=False):
        model = Mock()
        model.complete.return_value = json.dumps(reply)
        return interpret_recipe(prompt, context or self.context, model=model, approximate=approximate)[0]

    def test_crossed_mirror_and_reversed_clause_order(self):
        variations = (
            ('Bend your right knee a little while rotating your left palm upward.', 'right', 'left'),
            ('Rotate your right palm upward while bending your left knee a little.', 'left', 'right'),
        )
        for prompt, knee, palm in variations:
            with self.subTest(prompt=prompt):
                result = self.interpret(prompt, proposal())
                chosen = {row.definition_id: dict((p.name, p.value) for p in row.parameters)
                          for row in result.resolved.recipe.instances}
                self.assertEqual(chosen['knee.flex']['side'], knee)
                self.assertEqual(chosen['hand.orient']['side'], palm)
                self.assertTrue(all(row.status == 'fulfilled' for row in result.resolved.recipe.clause_coverage))

    def test_concurrent_nod_and_wave_preserve_overlap_and_count(self):
        reply = proposal(movement('nod', 'head.nod'),
                         movement('wave', 'arm.wave_gesture', clauses=('c2',), side='left', waves=2))
        result = self.interpret('Nod while waving twice with your left hand.', reply)
        a, b = [row.interval for row in result.resolved.scheduled_instances]
        self.assertLess(max(a.start_s, b.start_s), min(a.end_s, b.end_s))
        wave = next(row for row in result.resolved.recipe.instances if row.definition_id == 'arm.wave_gesture')
        self.assertEqual(dict((p.name, p.value) for p in wave.parameters)['waves'], 2)

    def test_affirmative_lying_reaches_surface_checks(self):
        with self.assertRaisesRegex(PlanError, 'Enable the preview seat'):
            interpret_action('Sit on a chair')
        plan, _ = interpret_action('Lie down')
        self.assertLess(plan.final_pose.get('root_pitch'), -65)

    def test_second_gesture_cannot_be_substituted_with_first(self):
        source = self.interpret('Nod then wave', proposal(movement('nod', 'head.nod'),
            movement('wave', 'arm.wave_gesture', clauses=('c2',))))
        context = replace(self.context, resolved=source.resolved)
        recipe = context.resolved.recipe
        first, second = recipe.instances
        prompt = 'Make only the second gesture slower.'
        reply = lambda key, params: {'schema_version': 1, 'operation': 'edit',
                                     'changes': [{'id': key, 'parameters': params}]}
        safe = self.interpret(prompt, reply(second.instance_id, {'tempo': 1.25}), context=context)
        self.assertEqual(safe.instance_changes[0].instance_id, second.instance_id)
        self.assertIs(context.resolved.recipe, recipe)
        with self.assertRaises(PlanError):
            self.interpret(prompt, reply('absent', {'duration_s': 2}), context=context)
        with self.assertRaises(PlanError):
            self.interpret(prompt, reply(first.instance_id, {'duration_s': 2}), context=context)

    def test_edit_rejects_stale_base_revision(self):
        stale = self.context.resolved.recipe.base_revision
        # A normal request reserves the active revision plus one.
        context = replace(self.context, entry=replace(self.context.entry, revision=stale + 2))
        reply = {'schema_version': 1, 'operation': 'edit',
                 'changes': [{'id': 'gesture', 'parameters': {'duration_s': 2.5}}]}
        with self.assertRaises(PlanError):
            self.interpret('Make only the gesture slower.', reply, context=context)

    def test_append_is_recognized(self):
        model = Mock()
        model.complete.return_value = json.dumps({**proposal(movement('nod', 'head.nod')),
                                                  'operation': 'append'})
        planned, _ = interpret_recipe('Append a nod', self.context, model=model)
        self.assertEqual(planned.resolved.recipe.operation, 'append')

    def test_bad_parameters_and_resource_limit(self):
        variants = (
            (selection(movement('nod', 'head.nod', angle='wide')), 'INVALID_PARAMETER'),
            (selection(movement('nod', 'head.nod', angle=500)), 'INVALID_PARAMETER'),
            (selection(*(movement(f'n{i}', 'head.nod') for i in range(c.MAX_INSTANCES + 1))), 'RESOURCE_LIMIT'),
        )
        for reply, code in variants:
            with self.subTest(code=code):
                model = Mock()
                model.complete.return_value = json.dumps(reply)
                trace = {}
                with self.assertRaises(c.MotionContractError) as error:
                    interpret_recipe('Nod your head 15 degrees', self.context, model=model, trace=trace)
                self.assertEqual(error.exception.code, code)
                self.assertEqual(model.complete.call_count, 1 if code == 'RESOURCE_LIMIT' else 2)
                self.assertTrue(all(row['validation_s'] >= 0 and row['cause'] for row in trace['attempts']))

    def test_impossible_hard_goal_fails_before_execution(self):
        goal = c.GoalSpec('g1', 'c1', c.ControlValue('left.hand.position', 'metre', 'world', (1., 0., 1.)),
                          c.TimeInterval(.3, .3), .01)
        row = selection(movement('nod', 'head.nod'), goals=[c.to_dict(goal)])
        with self.assertRaisesRegex(PlanError, 'no track'):
            decode_recipe_selection(json.dumps(row), self.context, {'c1': 'Nod'},
                                    {'head.nod'}, ('new',))

    def test_unsupported_and_conflicting_wave_counts(self):
        for prompt, model_count in (('Wave zero times.', 2), ('Wave 0 times.', 2),
                                    ('Wave six times.', 4), ('Wave eleven times.', 4),
                                    ('Wave twenty-one times.', 4), ('Wave -2 times.', 2),
                                    ('Wave 1.5 times.', 2), ('Wave twice 3 times.', 2), ('Wave twice, 3 times.', 2)):
            with self.subTest(prompt=prompt):
                reply = proposal(movement('wave', 'arm.wave_gesture', waves=model_count))
                with self.assertRaises(PlanError):
                    self.interpret(prompt, reply)

    def test_walk_counts_and_compound_requests_do_not_fall_back_to_default(self):
        counts = ('Walk 2 steps.', 'Walk two steps.')
        for prompt in counts:
            with self.subTest(prompt=prompt):
                result = select_common_foundation(prompt)
                self.assertEqual((result.name, dict(result.options)['steps']), ('walk', 2))
        for prompt in ('Walk zero steps.', 'Walk 0 steps.', 'Walk six steps.', 'Walk two steps 4 steps.'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(select_common_foundation(prompt))
                with self.assertRaises(PlanError):
                    self.interpret(prompt, proposal(movement('walk', 'pattern.steps', count=2)))
        for prompt in ('Walk 2 steps, then look left.', 'Walk two steps, then wave with your left hand.'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(select_common_foundation(prompt))
                model = Mock()
                unavailable = 'No supported transition for the added clause'
                model.complete.return_value = json.dumps({**proposal(), 'omissions': [
                    {'id': 'c1', 'explanation': 'Walking unavailable in this trial'},
                    {'id': 'c2', 'explanation': unavailable},
                ]})
                with self.assertRaisesRegex(PlanError, unavailable):
                    interpret_recipe(prompt, self.context, model=model)
                payload = json.loads(model.complete.call_args_list[0].args[0][1]['content'])
                self.assertIn(prompt.split('then ')[1].rstrip('.'), json.dumps(payload))

    def test_recipe_contract_accepts_exact_instance_budget(self):
        base = self.interpret('Nod', proposal(movement('nod', 'head.nod'))).resolved.recipe
        nod = base.instances[0]
        instances = (nod, *(replace(nod, instance_id=f'nod-{i}') for i in range(1, c.MAX_INSTANCES)))
        accepted = replace(base, instances=instances)
        self.assertEqual(len(accepted.instances), c.MAX_INSTANCES)
        with self.assertRaises(c.MotionContractError):
            replace(base, instances=(*instances, replace(nod, instance_id='extra-nod')))

    def test_prompt_and_model_character_limits(self):
        prompt = 'Nod ' + 'x' * 1996
        result = self.interpret(prompt, proposal(movement('nod', 'head.nod')))
        self.assertEqual(result.resolved.recipe.clause_coverage[0].source_clause, prompt)
        with self.assertRaisesRegex(PlanError, '1–2000'):
            interpret_action(prompt + 'x', model=Mock())
        model = LocalModel()
        with (patch.object(model, 'start') as start, patch.object(model, '_prompt_token_count', return_value=3000),
              patch.object(model, '_completion', return_value='ok') as complete):
            self.assertEqual(model.complete([{'role': 'user', 'content': 'x' * 22000}], {}), 'ok')
            self.assertEqual(complete.call_count, 1)
            with self.assertRaisesRegex(PlanError, 'too large'):
                model.complete([{'role': 'user', 'content': 'x' * 22001}], {})
            self.assertEqual(start.call_count, 1)


if __name__ == '__main__':
    unittest.main()
