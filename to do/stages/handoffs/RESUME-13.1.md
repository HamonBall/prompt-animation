# Handoff — Stage 13.1 object collision review

Updated 2026-12-14 at HEAD `349be48`. Complete for the validated scope, including the follow-up.
[Stage 13.1](../13.1-object-collision.md) covers static prop collision review.
See the [receipt](../receipts/13.1.md) and [API](../../../docs/contracts/scene-api-v1.md#object-collision-review).
Stage 08 remains paused. Stage 14 awaits explicit assignment.

## Done

- Implemented the shared prop topology, accelerated triangle and containment checks,
  scoped acquired contact, bounded sweeps for certified linear skin trajectories, and
  optional strict Blender motion review. Uncertified trajectories report uncertainty.
- Published the five analytic collision fixtures. All 71 affected Python checks
  passed. Demo and Mixamo native crossing/near-miss tests and native rollback passed.
- The native seated acquisition, experimental review, all nine native builder
  checks, and existing seat/floor regressions on both rigs passed.
- The diagnostic evidence job verified the asset and baked motion, rendered all 17
  frames for both rigs in front and side views, and stopped at review. All four
  contact sheets were inspected and bound to the saved motion hashes.
- Follow-up added conservative Blender 5.1 speed bounds for supported baked
  armature actions and actual subframe refinement for overlapping bounds.

## Remaining

- Stage 13.1 has no remaining gates. Stage 14 remains unassigned and owns
  automatic binding of versioned props and continuous support patches.

## Jobs

- Diagnostic job `artifacts/maintenance/jobs/stage13.1-collision/report.json`,
  plan `artifacts/stages/13.1/evidence-plan.json`. Initial session `30745`
  reached `needs_review`. Inspected and resumed from those manifests.
  Session `22038` reused and verified both cases and passed storage.
- Existing seat/floor job `artifacts/maintenance/jobs/stage13.1-regressions/report.json`,
  plan `artifacts/stages/13.1/regression-plan.json`, managed session `10120`.
  All four native runs passed. Corrected the compressed log verifier and recovered
  verification and storage from the original run without rebaking.
- Final whole-root inventory measured 4,257,915,468 retained bytes, an increase
  of 705,163 bytes, with zero temporary bytes and writer leases.
- Follow-up passed all 73 affected Python checks and the native witnesses,
  near miss, Demo and Mixamo normal wave reviews, saved Mixamo root-motion
  regression and rollback checks. Each wave cleared all 207 intervals.
  Unsupported Bézier interpolation remained uncertain. The final audit
  confirmed zero storage growth and zero writer leases.
