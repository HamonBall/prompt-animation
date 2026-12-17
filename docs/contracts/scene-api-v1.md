# Scene API v1

`avatar_app.scene_contracts` defines immutable plain-data records for requested
props. `dumps(record)` and `loads(RecordType, text)` use canonical versioned JSON.
`json_schema(RecordType)` returns a Draft 2020-12 structural schema. The Python
constructors and preflight enforce geometry, reference, ownership and budget
rules that require more than structural validation. Records include
`schema_version: 1` at each level, with explicit nulls for optional values.
See the [chair snapshot](../../tests/fixtures/scene_contracts/v1/chair-scene.json)
and [platform patch](../../tests/fixtures/scene_contracts/v1/add-platform.json).

## Authored records and transactions

| Record | V1 fields besides `schema_version` |
| --- | --- |
| `Placement` | `position` XYZ in metres, `orientation` unit quaternion in WXYZ order, `frame` equal to `world`. |
| `RequestProvenance` | Nonempty, unique `clause_ids` and `intent` of `scene_add` or `interaction`. |
| `ObjectSpec` | `object_id`, `version`, `kind`, `dimensions`, `unit` equal to `metre`, `placement`, `material`, `owned_generated`, and `provenance`. |
| `SceneSnapshot` | Nonnegative `revision`, ordered `objects`, and nullable `selected_object_id`. |
| `ObjectVersionRef` | `object_id` and `version`. |
| `ScenePatch` | `transaction_id`, `base_revision`, and three arrays `add` and `update` of `ObjectSpec`, and `remove` of `ObjectVersionRef`. |

Object IDs use the `obj.` namespace. Material keys use `material.` and select
one material per object, shared by its parts. A registered external object
has `owned_generated: false`. Register it with the dimensions and transform of
the supported shape it actually represents. A generated object must carry the
user clause that authorized its addition or update. All kinds use a
local bottom-center origin and +Z up. +Y faces forward. A plane has width and
depth only and is centered on its origin. Solids use width, depth and height.
A sphere uses one diameter on all axes. A cylinder uses one diameter on X/Y
and an independent height. Applicable dimensions are finite, positive, and
at most 10 m. Authored origins lie within a 20 m radius of the scene origin.
World geometry extends from that origin according to the object's dimensions
and orientation.

`apply_scene_patch(snapshot, patch)` validates a candidate in memory. An
empty patch returns the original snapshot. A nonempty patch with a matching
base revision returns a snapshot at the next revision. New, unused object
IDs start at version 1. An update carries the entire replacement spec, retains
its ID, and advances its version exactly once. A removal supplies the exact
current version. Update and removal require generated ownership. A patch
cannot target any ID more than once. Removing the selected object clears the
selection. Snapshot producers must advance revision when object data or
selection changes. The downstream publisher must recheck the base revision
against the live scene before publishing a candidate.

`scene_budget(objects)` counts the complete generated candidate after
assembly expansion, including unchanged generated objects. Limits are
64 meshes, 10,000 triangulated faces and 16 distinct generated material keys.
External objects and the preview floor are outside the generated-prop count.
The snapshot limit is 1,024 registered objects. Resource failure leaves the
original snapshot intact.

## Expanded geometry, supports and proxies

`describe_object(spec)` returns `ObjectDescription` containing the
authoritative `spec` and four derived arrays. IDs use stable part suffixes
under the object ID. Consumers use the object version alongside those IDs
for cache invalidation.

| Array | Fields and meaning |
| --- | --- |
| `visible_parts` | `part_id`, primitive `kind`, `dimensions`, world-center `placement` and `material`. A builder consumes these dimensions and centers directly. |
| `collision_proxies` | `proxy_id`, `object_id`, `object_version`, `visible_part_id`, `kind`, `dimensions`, the same world-center `placement`, plus `local_min` and `local_max` about the primitive center. Planar bounds have local Z equal to zero. |
| `surfaces` | `surface_id`, `object_id`, `object_version`, `visible_part_id`, top-center world `placement`, world `normal`, `region`, `size`, `contact_capability` and `anchor_kinds`. A rectangle uses local width and depth. A disk records its diameter twice. |
| `landmarks` | `landmark_id`, `kind` of `top_center` or `seat_center`, `surface_id` and world `placement`. |

| Kind | Visible parts and triangulated budget |
| --- | --- |
| Box | One box, 12 triangles. |
| Plane | One rectangle, 2 triangles. |
| Sphere | One sphere using 16 radial segments, 8 pole-to-pole latitude intervals, and 224 triangles. No planar support top. |
| Cylinder | One cylinder using 16 radial segments, 60 triangles including cap triangulation without center vertices. Its top support disk is inscribed inside the 16-sided cap. |
| Chair | Seat, back and four legs, 72 triangles. Seat top at 52% of height, with the back occupying the rear 8% of its depth. The seat region excludes that strip. |
| Stool | Seat and four legs, 60 triangles. Seat top at full height. |
| Table | Top and four legs, 60 triangles. Table top at full height. |
| Platform | One box deck, 12 triangles. Deck top at full height. |

Chair, stool and table use a slab 10% as thick as the slab's top height.
Each leg is 12% of the total width and depth and reaches the underside of
its slab. Chair backs extend from the seat height to the full height. Back
and leg parts have proxies and no support region. A tilted or downward-facing
top carries `visual_collision_only` with an empty anchor list. An upward
top within `1e-8` of world vertical in its horizontal normal components
carries `horizontal_top`. Seats offer the `pelvis` anchor. Other horizontal
tops offer `sole`, `heel`, `forefoot`, `knee`, `palm`, `pelvis` and
`back`. Eligibility does not establish a reachable motion.

`contact_surface(surface, anchor, name=None)` hands the existing solver
an axis-aligned `motion.Surface` at the resolved world height. For yawed
rectangles it uses a conservative inscribed rectangle. For disks it uses
an inscribed square. Keep the full `SurfaceSpec` for operations that can
consume the oriented region. To adapt a resolved chair seat to the legacy
path, use `anchor='pelvis', name='seat'` and retain `Surface()` as the
existing floor. The adapter rejects seats outside the legacy height
range of 0–2 m or smaller than 0.1 m in either inscribed dimension.

`CollisionIssue` reserves the versioned report fields for Stage 13.1.
It carries `interval_s`, `avatar_part`, `object_id`, `object_version`,
`proxy_id`, `kind`, `method`, `classification`, and optional
`clearance_m` and `penetration_m`. Proxies describe geometry and its
visible-part correspondence. Collision clearance requires the Stage 13.1
checker and its measured coverage.

## Planner request entry point

`avatar_app.planning.action_interpreter.interpret_scene_request(text, snapshot,
transaction_id)` returns a `SceneRequestPlan`. Its `requests` carry the
user clause ID and text, intent, kind, reference mode and optional object ID.
Its `bindings` carry the clause ID, status (`existing`, `proposed`, or
`unsupported`), optional versioned object reference and optional surface ID.
Its `patch` has already been checked against the supplied snapshot. The
structural schema is available through
`avatar_app.planning.scene_requests.scene_request_schema()`.

V1 recognizes bounded requests to add or create named primitives and
assemblies, and chair requests with `sit on` or `use`. An indefinite
`sit on a chair` reuses a single existing chair or proposes one simple
chair if none exists. `Use this chair` requires a selected chair and
`use chair obj.<id>` resolves that exact registered ID. Multiple unqualified
matches, missing explicit references and unusable seats raise contract
errors. `Put your left hand on the table` binds a table's horizontal
top and preserves the chosen side. A hand request without a side uses
the right hand. An explicit simple-room request is retained with an
`unsupported` binding and no patch additions. Motion-only and metaphor
clauses do not supply object authorization. Creation defaults to the world
origin with the default material in the plain-data resolver. The Blender
interaction adapter places proposed chairs and explicitly requested tables
relative to the avatar. The existing
`interpret_action` floor and preview-seat behavior remains available.

## Blender builder

`avatar_app.blender.objects` builds directly from the v1 generated object
specs on Blender's main thread. Call `scene_snapshot(scene)` for the
current revision and generated specs, then use one of these entry points.

| API | Effect |
| --- | --- |
| `build_objects(scene, specs, base_revision=..., transaction_id=...)` | Stage a tuple of additions in a detached owned collection. |
| `update_objects(scene, patch)` | Stage a versioned add, update or removal. Retain the Blender objects for unchanged specs. |
| `commit_candidate_objects(candidate)` | Recheck the live snapshot and candidate geometry, publish the candidate collection and return the committed snapshot. Retire superseded owned data after publication. |
| `discard_candidate_objects(candidate)` | Drop staged resources and preserve the live scene. Safe to repeat on a closed handle. |

Both staging methods return `CandidateObjects`. Read `snapshot`,
`descriptions`, `surfaces`, `collision_proxies`, and the read-only
`objects_by_part` mapping. A proxy's `visible_part_id` is the mapping key
for the corresponding Blender mesh object. Those objects carry
`avatar_prop_object_id`, `avatar_prop_version`, and `avatar_prop_part_id`
custom properties. For evaluated world geometry after publication, use the
object in the scene's current dependency graph. A discarded handle's newly
created Blender objects must no longer be used.

The owned collection stores the canonical snapshot on
`avatar_prop_snapshot_v1`. The builder reads it from the live scene during
staging and commit. One pending candidate per scene is supported. A stale
or failed commit discards its candidate and preserves the live collection.
All supported v1 primitive topologies are built without subdivisions or
modifiers. Actual Blender triangulation must match the declared part counts
before publication. Meshes and palette materials are released when the
builder no longer owns them and Blender reports no remaining users.

The supported keys have the `material.` prefix. Their names are
`default`, `preview-seat`, `oak`, `walnut`, `sand`, `ivory`,
`charcoal`, `slate`, `rust`, `ochre`, `olive`, `moss`, `teal`,
`blue`, `plum`, or `clay`. Keys share a material across parts and
scenes. `obj.preview-seat` is reserved for the existing seat control. It
uses the stool geometry, existing center and height, and the `seat`
contact alias. Avatar meshes and other user scene content are outside the
owned collection. Prompt-to-object motion binding is a downstream consumer.

## Object collision review

`avatar_app.blender.object_collision.prepare_collision_scene(snapshot)`
prepares immutable bounds and oriented clipping planes for the exact
convex primitive parts used by the Blender builder. Chairs and other
assemblies are checked part by part. The cache key includes the versioned
proxy, visible primitive transform and dimensions, and support surface.
Rebuild for a different scene snapshot. External props need a separate
verified collision representation.

`review_object_collisions(samples, collision_scene, policy, *,
interpolation='sampled', cancelled=...)` reviews the ordered evaluated
skin samples. `review_swept_interval(previous, current, collision_scene,
policy, *, interpolation='sampled')` also checks an isolated interval
and its endpoints. A `CollisionSample` supplies its time in seconds,
per-mesh world vertices and triangle indices, optional triangle part
labels, and acquired contact records. Closed meshes use point containment
where needed. Unclassified containment produces uncertainty. Open sheets
can be declared with `SkinMesh.solid=False` when their intended meaning is
surface geometry.

A `CollisionPolicy` record allows at most 0.003 m commanded contact
allowance, four bisections and 2,048 candidate pairs per interval. Swept
clearance from the plain-data API requires `interpolation='linear_vertices'`
backed by the caller's actual continuous geometry, with matching topology and
part labels. The Blender adapter also supports the bounded armature path below.
Samples alone return `uncertified-motion-path` when props exist. The sweep tests
conservative part and triangle bounds and bisects overlaps. If the bound
still overlaps without a witness at the refinement limit, the result stays
uncertain. Overflow reports `resource-limit`.

The Blender 5.1 adapter certifies the app's single-layer, integer-keyed,
linear translation, scale and quaternion action channels. It bounds the
angular speed of each normalized quaternion curve, propagates transform-speed
bounds through ordinary bone parenting, and uses the contributing bone bounds
for linear vertex-group skinning. The closest endpoint and the speed bound
enclose each moving vertex for the entire interval, with a 0.05 mm world-space
rounding allowance. The sweep uses the original face vertices so a diagonal
change in evaluated triangulation does not invalidate the enclosure. For
overlaps the adapter evaluates actual Blender subframes, within the same
four-bisection and candidate-pair limits.

The certificate supports regular inherited bone rotation and scale, static
external parenting, and ordinary armature object transforms. Bézier or
fractional keys, NLA blending, drivers, constraints, shape keys, segmented
B-bones, envelope or dual-quaternion skinning, time remapping and unsupported
modifier stacks fall back to uncertainty. An interval near a singular
quaternion or scale also falls back. The derivative model follows the
[Blender 5.1 bone transforms](https://raw.githubusercontent.com/blender/blender/v5.1.0/source/blender/blenkernel/intern/armature.cc)
and [linear deformation mixer](https://raw.githubusercontent.com/blender/blender/v5.1.0/source/blender/blenkernel/intern/armature_deform.cc).

A contact record identifies one authored skin patch, the support surface,
the object version and the permitted anchor kind. Only its clipped region
within that horizontal surface's contact allowance can pass. Other skin
parts and other proxies remain active. Exact intersection witnesses carry
the object part, method and time, with null distance and depth when those
values were not measured. Common endpoint contact records can authorize the
same patch at a probed subframe. They do not prove continuous scoped contact,
so a swept contact overlap can still be unresolved.

Pass `BlenderCollisionReview(prepared_scene, ...)` as the optional
`object_review` to Blender's action build to review evaluated skin before
publication. The adapter verifies its live or staged object snapshot. A
normal motion review rejects both intersection and uncertainty. Experimental
review may retain a labelled quality failure, while malformed data and
resource overflow still abort. A failed or cancelled bake restores the
prior action and discards a bound staged object candidate. The staged
candidate remains the caller's responsibility after a successful motion
review unless the reviewer requests coordinated publication.

## Object-dependent motion

The Avatar prompt path binds a supported chair sit or table palm acquisition
against the versioned prop and resolved top before compilation. It sends the
same geometry to the support solver and full-prop reviewer. A staged chair
appears when the checked action publishes. Explicit prop-only requests publish
independently and leave the previous action in place.

The contact allowance applies to the matching version, top region and
calibrated skin patch. Blender sweeps retain the original polygon labels.
When both ends of a certified interval hold the same support, the swept
polygon's displacement bound must remain within the contact depth where
it can intersect the support. Other parts and all chair legs and backs
remain in the review. An unresolved interval prevents publication.

Supported gestures and recipe corrections use the object's measured
contact and recheck geometry and collision clearance. A changed bound
object requires a new interaction. Open skin can clear a containment
query when a complete line through the prop center is provably disjoint
from the skin. Other open-volume containment ambiguities remain uncertain.
