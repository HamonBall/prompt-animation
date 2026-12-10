# Handoff — Stage 10 AI planning

Updated 2026-12-07 at HEAD `ca66b18`. Complete for the validated planning scope.
Assignment [Stage 10](../10-ai-planner.md). Stage 08 remains paused. Stage 11 owns correction application and awaits assignment.

## Done

- Added the Stage 10 selection schema, checked recipe decoder, composer/compiler handoff and scoped correction proposals.
- The synchronous and modal prompt flows share the optional-reference fallback.
- 93 planner, runtime, preset, reference, retrieval, composition and compiler unit checks passed after the schema fixes.
- Native demo and Mixamo regressions passed. Foreground offline modal, playback and cancellation checks passed. See the [partial receipt](../receipts/10.md).
- Fresh compound inference compiled and baked 229 frames with no retry. Saved playback matched all measured controls and both lossless views were rendered and inspected. Visual acceptance stays open because the head remains pitched down 35° after the initial dip, through both correctly ordered left-hand waves.
- The first seven-case batch recorded five contract failures and two numeric passes with semantic issues. The fix constrains checked support and mode, limits wrist fields to a single bilateral representation, uses a scoped edit response, requires nod recovery and rejects zero-motion coverage.
- Post-fix validation: 98 unit checks passed. The corrected recorded compound selection passed 289 frames and bundle verification. A separate native probe verified both wrist positions and both elbow planes over 49 frames from the prepared bent-elbow fixture.
- The corrected eight-case batch passed knee/palm and a nonzero metaphor, then failed on model-authored bookkeeping and geometry. Stage 10 now asks for compact movement selections and only asks for parameter changes on edits. The app supplies IDs, versions, ordering, constraint coverage, checked support and measurable spatial goals where it has a calibrated binding.
- The new path passed 99 focused tests and the native Demo UI regression. The recorded compound choices compiled and baked 274 frames with generated sequencing and bundle verification. The native wrist probe generated four measured goals and passed 49 frames from the prepared chest-height pose.
- Fresh structured pilot passed both cases. The compound bake has 304 frames, a 20° nod returning to its exact starting pitch, and a sequential two-wave left-hand gesture. The 91-frame spatial case held four hard goals from the prepared entry.
- Wrist/elbow front and side review passed for the prepared hold. Both entire frame sheets were inspected and tied to the verified motion and lossless media in `artifacts/stages/10/review/wrist-elbow-structured/inspection.json`.
- The six-case batch passed numeric/metamodel checks for metaphor, takeoff approximation, scoped edit, held-out greeting and held-out standing. Mixed knee/palm failed because both attempts omitted the explicit knee action. The strict batch gate kept the stage partial.
- Completed actual front and side review on the five remaining saved previews. Resuming the review job reused all five cases and passed storage. The held-out greeting's two full sheets match the compound sheets byte-for-byte.
- The applied limb fix binds the explicit knee side independently of the palm side and verifies a palm-up rotation with the registry. The original forearm twist never pointed the palm up. The new native replay passed 268 frames and measured overlapping left-knee flexion and an upward right palm.
- The corrected route also passed the native Mixamo replay. It had 268 frames, including 139 frames with both the left-knee flexion and the upward right palm within the probe thresholds.
- The affected suite passed 100 tests. Replaying all seven previously passing outputs under the tested patch produced exactly the same recipes and executable motions or edit proposal. Verified the applied file hashes and reviewed motion hashes in `artifacts/stages/10/review/limb-fix-equivalence/report.json`.

## Closure and limits

- The final mixed-limb trial passed fresh local inference and a 268-frame bake. It measured 133 simultaneous knee/palm frames. The front and side reviews passed and retained both lossless views.
- Final validation passed 101 tests and reviewed all seven saved Demo motion previews. The final artifact audit passed at 4,202,745,907 retained bytes, with zero temporary bytes and zero active writer leases.
- The wrist case holds a compatible prepared bent-elbow pose. The grounded flight approximation discloses the omitted swimming stroke. Stage 11 owns applying edits and appending at the measured endpoint. Stage 08 remains paused.

## Validation and workspace

- The previous managed compound runner reached model validation and failed on malformed relation and goal fields. Its raw output remains in `artifacts/stages/10/compound/planner-trial.json`. The repaired replay passed 244 frames and schema-v2 save/verification from the normal app-load pose. Evidence: `artifacts/stages/10/compound/replay-check.json`. The affected unit suite passed 93 tests.
- Compound reports: `artifacts/maintenance/jobs/stage10-compound-fresh/report.json` completed and `artifacts/maintenance/jobs/stage10-compound-review/report.json` reached review. The evidence index is `artifacts/stages/10/review/compound-fresh/review-index.json`. There is no visual acceptance record.
- The corrected live batch, session `4758`, failed strict verification. Its report is `artifacts/maintenance/jobs/stage10-corrected-live/report.json`.
- Structured pilot completed in 406.926 s. Report: `artifacts/maintenance/jobs/stage10-structured-pilot/report.json`. The compound required one retry after a spurious omission about an alternative movement. The wrist case used one completion.
- Remaining live checks finished in session `29871`; report: `artifacts/maintenance/jobs/stage10-structured-batch/report.json`. All case outputs are saved. The aggregate gate failed only `knee-palm-structured`.
- The wrist job reached review in session `44534`. After actual inspection, session `15889` reused the verified media and passed storage. Report: `artifacts/maintenance/jobs/stage10-structured-wrist-review/report.json`.
- The grouped visual job completed after review in session `63806`. Report: `artifacts/maintenance/jobs/stage10-structured-visual/report.json`. Index: `artifacts/stages/10/review/visual/review-index.json`.
- The bound mixed-limb run completed after review in session `17055`. Job report: `artifacts/maintenance/jobs/stage10-knee-palm-bound/report.json`. Review: `artifacts/stages/10/review/knee-palm-bound/inspection.json`. No Stage 10 jobs remain active.
- Pre-batch accounting: 4,171,988,566 retained bytes, 58,720,256 estimated additions, 16,777,216 temporary reservation. Before expanding renders, the first lossless compaction candidates are the Demo and Mixamo Stage 05.1b `pelvis.circle.max` frame sets (50,266,630 PNG bytes combined). Retain coverage and verify decoded frames and manifest references before any retirement. No historical compaction has been applied.

## Regression follow-up

- The [regression plan](../10-ai-planner-test-plan.md) records execution against the completed Stage 10 source. The original 21 unit tests passed. New assertions found wrong ordinal edit targeting, an accepted stale patch base, spelled-out zero and contradictory counts. The configured tokenizer exposed a character-limit case that exceeds the model's token context.
- On December 10, both regression visual jobs passed review and storage after inspection of the front and side sheets. Fresh concurrent inference passed after one retry and baked 169 frames. The fresh mirror response passed its recorded replay after the test harness serialization correction. The wrist-only control rejected the missing bend-plane goals. The regression plan records all 10 outcomes and the remaining product findings.

## Fix verification

- Implemented edit targeting by playback position, stale-base rejection, explicit count validation and actual token-budget enforcement before local inference. All 115 affected unit tests passed in 21.375 s. The first fixed mirror bake again held both targets for 133 frames and validated the original inspected playback by source inputs and identical measured samples.
- Managed verification completed in session `24192` in 505.640 s. All 10 plan cases passed, supported by 13 passing native trials, the real tokenizer boundary probe and the foreground playback and late-result checks. Five native reruns matched inspected playback. The [regression plan](../10-ai-planner-test-plan.md) maps each case to evidence. The final storage audit passed at 4,210,927,887 retained bytes with zero temporary bytes and zero active writers. [Managed report](../../../artifacts/maintenance/jobs/stage10-regression-fixed/report.json)
