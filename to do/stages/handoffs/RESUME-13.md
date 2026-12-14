# Handoff — Stage 13 object builder

Updated 2026-12-14 at HEAD `1e3cafc`. Complete for the validated scope.
[Stage 13](../13-object-builder.md) covers native object construction, transactional
publication and the legacy preview-seat adapter. See the
[receipt](../receipts/13.md) and [builder API](../../../docs/contracts/scene-api-v1.md#blender-builder).
Stage 08 remains paused. Stage 13.1 awaits explicit assignment.

## Done

- Implemented detached Blender staging with owned collections, versioned part tags,
  low-poly primitives, palette reuse and stale, failure and cancellation handling.
- Integrated the existing seat controls through the Stage 12 stool spec with the
  existing placement and contact bounds.
- Verified mesh-to-proxy correspondence for all eight prop kinds. The tested chair's
  37° yawed top aligned to within `5.96e-8` m in the native geometry case.

## Remaining

- Stage 13 has no remaining gates. Stage 13.1 owns collision classification and can use
  the versioned proxy IDs and `CandidateObjects.objects_by_part` mapping.

## Validation and workspace

- All 65 affected Python tests and five native builder checks passed. The existing viewport
  check and the Demo and Mixamo seat and floor gates also passed. Blender's shutdown
  diagnostic for 315 blocks reproduced on the committed predecessor.
- The follow-up reran all nine native builder tests, including four added cases for
  independent scenes, stale live edits, mixed patches at the mesh limit and registered
  seat controls. All passed in 2.490 s of test time. See the [case matrix](../receipts/13.md#follow-up-test-cases).
- Initial and final inventories both measured 4,257,210,305 retained bytes, zero temporary
  bytes and zero writers. No retained evidence was produced or retired.
- No commit or staging requested. README remains frozen.
