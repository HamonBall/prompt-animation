"""Narrow planner requests for explicit scene additions and horizontal support."""
from dataclasses import dataclass
from hashlib import sha256
import re
from typing import Annotated, Literal

from ..movement_library import contracts as c
from .. import scene_contracts as scene


_ADD = re.compile(
    r'(?:please\s+)?(?:add|create)\s+(?:(?:a|an)\s+)?(?:simple\s+)?'
    r'(box|plane|sphere|cylinder|chair|stool|table|platform|room)', re.I)
_CHAIR = re.compile(
    r'(?:please\s+)?(?P<verb>sit(?:\s+down)?\s+on|use)\s+'
    r'(?:(?P<article>a|the|this|that)\s+)?chair'
    rf'(?:\s+(?P<id>{scene.OBJECT_ID_PATTERN}))?(?:\s+slowly)?', re.I)
_TABLE = re.compile(
    r'(?:please\s+)?(?:put|place|rest)\s+(?:(?:your|my|a|the)\s+)?'
    r'(?:(?P<side>left|right)\s+)?hand\s+on\s+'
    r'(?:(?P<article>a|the|this|that)\s+)?table'
    rf'(?:\s+(?P<id>{scene.OBJECT_ID_PATTERN}))?', re.I)
_DEFAULT_DIMENSIONS = {
    'box': (.5, .5, .5), 'plane': (1., 1.), 'sphere': (.5, .5, .5), 'cylinder': (.5, .5, .5),
    'chair': (.46, .46, .86), 'stool': (.42, .42, .46), 'table': (1.2, .7, .74), 'platform': (1., 1., .2),
}
RequestedKind = Literal['box', 'plane', 'sphere', 'cylinder', 'chair', 'stool', 'table', 'platform', 'room']


@dataclass(frozen=True)
class SceneRequest(c.Record):
    clause_id: c.ID
    clause: c.Text
    intent: Literal['scene_add', 'interaction']
    kind: RequestedKind
    reference: Literal['new', 'if_missing', 'existing', 'selected', 'id']
    object_id: scene.ObjectId | None

    def _validate(self):
        if (self.reference == 'id') != (self.object_id is not None):
            c.fail('INVALID_PARAMETER', 'An explicit object reference needs exactly one object ID')
        if self.intent == 'scene_add' and self.reference != 'new':
            c.fail('INVALID_PARAMETER', 'An addition must request a new prop')
        if self.intent == 'interaction' and (self.kind not in ('chair', 'table') or self.reference == 'new'):
            c.fail('INVALID_PARAMETER', 'Horizontal support requests resolve an existing or proposed chair or table')

    @property
    def support_anchor(self):
        return 'pelvis' if self.kind == 'chair' else 'palm'

    @property
    def hand_side(self):
        match = _TABLE.fullmatch(self.clause)
        return (match['side'] or 'right').lower() if match else None


@dataclass(frozen=True)
class SceneBinding(c.Record):
    clause_id: c.ID
    status: Literal['existing', 'proposed', 'unsupported']
    object_ref: scene.ObjectVersionRef | None
    surface_id: c.ID | None


@dataclass(frozen=True)
class SceneRequestPlan(c.Record):
    requests: Annotated[tuple[SceneRequest, ...], c.Rule(max_length=c.MAX_INSTANCES)]
    bindings: Annotated[tuple[SceneBinding, ...], c.Rule(max_length=c.MAX_INSTANCES)]
    patch: scene.ScenePatch


def _request(clause_id, clause):
    if match := _ADD.fullmatch(clause):
        return SceneRequest(clause_id, clause, 'scene_add', match[1].lower(), 'new', None)
    chair = _CHAIR.fullmatch(clause)
    if match := chair or _TABLE.fullmatch(clause):
        article = (match['article'] or '').lower()
        if match['id'] is not None:
            reference = 'id'
        elif article in ('this', 'that'):
            reference = 'selected'
        elif article == 'a' and chair and chair['verb'].lower().startswith('sit'):
            reference = 'if_missing'
        else:
            reference = 'existing'
        return SceneRequest(clause_id, clause, 'interaction', 'chair' if chair else 'table',
                            reference, match['id'])
    return None


def has_support_intent(clauses):
    return any(request.kind in ('chair', 'table')
               for key, clause in clauses.items() if (request := _request(key, clause)) is not None)


def _support_object(request, objects, selected_object_id):
    if request.reference in ('id', 'selected'):
        explicit_id = request.object_id if request.reference == 'id' else selected_object_id
        candidates = tuple(item for item in objects if item.object_id == explicit_id and item.kind == request.kind)
    else:
        candidates = tuple(item for item in objects if item.kind == request.kind)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates and request.reference == 'if_missing':
        return None
    if candidates:
        c.fail('CONSTRAINT_CONFLICT', f'Specify which existing {request.kind} to use')
    c.fail('UNKNOWN_ID', f'The requested {request.kind} is unavailable. Add a {request.kind} or select an existing one.')


def resolve_scene_requests(clauses, snapshot: scene.SceneSnapshot, transaction_id: c.ID) -> SceneRequestPlan:
    """Derive requests exclusively from user-authored clauses and preflight the candidate."""
    c.check_type(transaction_id, c.ID, 'scene.transaction_id')
    requests = tuple(request for key, clause in clauses.items() if (request := _request(key, clause)) is not None)
    additions, bindings = [], []
    for request in requests:
        if request.kind == 'room':
            bindings.append(SceneBinding(request.clause_id, 'unsupported', None, None))
            continue
        interaction = request.intent == 'interaction'
        spec = _support_object(request, (*snapshot.objects, *additions),
                               snapshot.selected_object_id) if interaction else None
        if spec is None:
            digest = sha256(f'{transaction_id}/{request.clause_id}'.encode()).hexdigest()[:24]
            spec = scene.ObjectSpec(f'obj.{request.kind}.{digest}', 1, request.kind, _DEFAULT_DIMENSIONS[request.kind],
                                    scene.Placement((0, 0, 0)), 'material.default', True,
                                    scene.RequestProvenance((request.clause_id,), request.intent))
            additions.append(spec)
        surface = scene.describe_object(spec).surfaces[0] if interaction else None
        if surface is not None and request.support_anchor not in surface.anchor_kinds:
            c.fail('UNRESOLVED_SURFACE', f'The requested {request.kind} lacks a compatible horizontal support')
        bindings.append(SceneBinding(
            request.clause_id, 'proposed' if spec in additions else 'existing',
            scene.ObjectVersionRef(spec.object_id, spec.version), surface.surface_id if surface else None))
    patch = scene.ScenePatch(transaction_id, snapshot.revision, add=tuple(additions))
    scene.apply_scene_patch(snapshot, patch)
    return SceneRequestPlan(requests, tuple(bindings), patch)


_RECORD_TYPES = (*scene.RECORD_TYPES, SceneRequest, SceneBinding, SceneRequestPlan)


def scene_request_schema():
    return c.json_schema(SceneRequestPlan, record_types=_RECORD_TYPES, namespace='scene')
