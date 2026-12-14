"""Registry-derived selection schema for the local recipe planner."""

from ..movement_library import contracts as c


def object_schema(properties, required=None):
    return {
        'type': 'object', 'properties': properties, 'additionalProperties': False,
        'required': list(properties if required is None else required),
    }


def array_schema(items, maximum=c.MAX_INSTANCES):
    return {'type': 'array', 'items': items, 'maxItems': maximum}


def proposal_schema(definitions, clause_ids, operation, parameter_choices):
    """Constrain the model to selections. The application builds recipe bookkeeping."""
    clause = {'enum': list(clause_ids)}
    selections = []
    for definition in definitions:
        if definition.kind == 'style':
            continue
        choice = parameter_choices.get(definition.id, {})
        names = {spec.name for spec in definition.parameter_specs}
        names.intersection_update(choice.get('names', names))
        names.difference_update(choice.get('fixed', {}))
        selections.append(object_schema({
            'movement': {'enum': [definition.id]},
            'parameters': parameter_object(definition, names=names),
            'clauses': {**array_schema(clause, len(clause_ids)), 'minItems': 1},
        }))
    omissions = object_schema({'id': clause, 'explanation': {'type': 'string', 'minLength': 1}})
    return object_schema({
        'schema_version': {'enum': [1]},
        'operation': {'enum': [operation]},
        'selections': array_schema({'anyOf': selections}) if selections else {'enum': [[]]},
        'omissions': array_schema(omissions, len(clause_ids)) if clause_ids else {'enum': [[]]},
    })


def parameter_schema(spec):
    if spec.type == 'enum':
        schema = {'enum': list(spec.enum_values)}
    elif spec.type in ('vector', 'quaternion'):
        schema = {'type': 'array', 'items': {'type': 'number'},
                  'minItems': spec.dimensions, 'maxItems': spec.dimensions}
    else:
        schema = {'type': spec.type}
    limits = schema.get('items', schema)
    if spec.minimum is not None:
        limits['minimum'] = spec.minimum
    if spec.maximum is not None:
        limits['maximum'] = spec.maximum
    return {'anyOf': [schema, {'type': 'null'}]} if spec.nullable else schema


def parameter_object(definition, *, patch=False, fixed=None, names=None):
    fixed = fixed or {}
    specs = tuple(spec for spec in definition.parameter_specs if names is None or spec.name in names)
    return object_schema({spec.name: {'enum': [fixed[spec.name]]} if spec.name in fixed
                          else parameter_schema(spec) for spec in specs},
                         (spec.name for spec in specs
                          if not patch and spec.required and not spec.has_default))


def edit_schema(targets, parameters=None, *, fixed=None):
    """Offer scoped parameter changes. Coverage is derived from the chosen IDs."""
    choices = [object_schema({
        'id': {'enum': [instance_id]},
        'parameters': parameter_object(definition, patch=True, fixed=fixed,
                                       names=parameters(definition) if callable(parameters) else parameters),
    }) for instance_id, definition in targets]
    return object_schema({
        'schema_version': {'enum': [1]},
        'operation': {'enum': ['edit']},
        'changes': {**array_schema({'anyOf': choices}), 'minItems': 1},
    })
