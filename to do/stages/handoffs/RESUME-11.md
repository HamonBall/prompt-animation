# Handoff — Stage 11 precise corrections

Updated 2026-12-14 at HEAD `6c106fc`. Complete for the validated scope. See the [receipt](../receipts/11.md).
Assignment [Stage 11](../11-precise-corrections.md). Stage 08 remains paused.
Stage 12 requires its own assignment.

## Done

- The prompt transaction retains the source recipe, compiled map, measured playback and action identity. Registered patches recompile the full recipe and compare protected channels and support before publishing. Append plans from the solved exit and checks the rebaked prefix and seam.
- Added optional patch fields for half-speed playback of one frame-aligned recipe and a gesture that fits a named step in an alternating pattern. Conflicting hard-goal timing and unrelated schedule changes reject before commit.
- Native wave-side and measured append passed on Demo and Mixamo. Native Mixamo stale/cancel rollback passed. The later Demo smoke also passed half speed and append after the slowdown. The Demo step, gesture and head-turn case passed a wrist-only edit.
- All 63 affected unit checks passed, including eight Stage 11 checks for timing locks, second-step compiler placement, and the scoped side schema when tempo and count are preserved.
- The first two foreground trials hit a local connection deadline. A same-machine HTTP probe failed with Windows error 10013. The escalated trial reached the real model and the model's patch was rejected for exceeding the requested side scope. The next trial applies the narrowed schema.
- The scoped foreground run passed with 130 matched frames, 0.003314° angular and 0.001189 mm position residuals, and unchanged root and planted anchors. The initial native matrix passed 9 of 16. The Mixamo prompt sequence exceeded its 150 s deadline. Both phase cases rejected the alternate-step support descriptor, and both elbow and airborne cases rejected measured arm coupling.
- Corrected the alternate-step support call to use the verified support-only tracks. The edit comparison recognizes alternate-frame coordinates for a moved hand and reports angular changes required by the existing IK chains. The elbow case still compares its fixed wrist in both coordinate frames. Demo phase, elbow and airborne pilots pass. An isolated rerun saves validated storage-v2 review bundles, and the real foreground correction is rerunning on the current producer source.
- The final-source live Mixamo foreground run passed with the same 130 matched frames and residuals. The Demo airborne pilot also passed saved-motion playback and publication. Its 142-frame front and side views were inspected, and the resumed render job passed storage while reusing the verified media.
- The final live Mixamo wave was inspected in full from both views. The right arm waves once and lowers. The other arm, standing profile and planted feet stay steady. Resuming the job reused the verified media and passed storage.
- The timeout recovery passed all 16 native cases and all 63 affected unit checks. It reran the four timed-out Mixamo cases (`prompt`, `phase`, `knee`, and `seat`) and verified all saved bundles.
- Native visual generation stopped at the first 325-frame clip because the 144 px renderer reserved 108,390,400 bytes for one view. The reserve exceeded the available 4 GiB headroom. Relaunch schedules the longest clips first and sizes both views at 96–144 px against the unchanged per-render and per-encode budgets. Frame coverage and lossless verification remain required.
- The next attempt verified and published the Demo travel views, then Blender exited with an Intel `ig9icd64.dll` access violation. The failed process was recorded as a failure. A separate recovery check validated the saved-motion hash, case inputs, playback report, both FFV1 files and sheets for that clip and all other published clips. No temporary bytes or active writers remained. Nine native clips now have actual front and side review records, including the earlier Demo airborne pilot.

## Remaining, in order

- Stage 11 has no remaining gates. Stage 12 awaits explicit assignment.
- The December 14 recheck passed the affected unit suite, three native checks and the audit of all 17 saved clips. See the [revalidation record](../receipts/11.md#revalidation-on-december-14).

## Validation and workspace

- First foreground report `artifacts/maintenance/jobs/stage11-live-edit/report.json`, failed verification after the local model loading timeout.
- Scoped foreground managed session `41535`, `artifacts/maintenance/jobs/stage11-live-edit-scoped/report.json`. Launched with approved loopback access. Plan `artifacts/stages/11/live-edit-retry-plan.json`. Earlier reports remain in `stage11-live-edit-retry` and `stage11-live-edit-loopback` under the same jobs directory.
- Native matrix managed session `86489`, `artifacts/maintenance/jobs/stage11-native/report.json`. Plan `artifacts/stages/11/native-plan.json`. Unit and isolated two-rig rows are recorded in `artifacts/stages/11/native/numeric.json`.
- Final native managed session `37860`, `artifacts/maintenance/jobs/stage11-native-final/report.json`. Final loopback foreground session `70414`, `artifacts/maintenance/jobs/stage11-live-final/report.json`. Render pilot session `5776`, `artifacts/maintenance/jobs/stage11-visual-pilot/report.json`.
- Live visual review and storage completed in session `28368` at `artifacts/maintenance/jobs/stage11-visual-live-final/report.json`. Pilot review completed in session `1528`. The corresponding `inspection.json` records are in `artifacts/stages/11/live-edit-final/` and `artifacts/stages/11/native-preview/demo/air/`.
- Timeout recovery completed in session `62255`, `artifacts/maintenance/jobs/stage11-native-recovery/report.json`. Native visual recovery `70322` rendered and verified the last seven clips. Both complete views of each were inspected and linked to the saved media. Closing session `22375` verified all 16 native review records and passed storage without new renders. The separately inspected live Mixamo correction also passed identity checks. Reports: `artifacts/maintenance/jobs/stage11-visual-native-reviewed/report.json` and `artifacts/stages/11/final-storage.json`.
- Relaunch preflight verified every source bundle, the reusable media, and output confinement. Retained storage was 4,238,747,203 bytes with 56,220,093 bytes of headroom, zero temporary bytes and zero active writer leases. Estimated retained growth was 53,165,280 bytes across the pending clips and the outer temporary reservation was 64 MiB. No history retired.
- The pre-Stage-11 live audit measured 4,210,927,887 retained bytes, zero temporary bytes and zero writers. Initial headroom under 4 GiB was 84,039,409 bytes. The retry reserves 24 MiB for retained growth and 32 MiB for temporary files.
- Before bulk rendering, the lossless compaction inventory includes the Demo and Mixamo Stage 05.1b `pelvis.circle.max` sets. Both are complete v2 bundles with 1,007 frames per view. Their 4,028 front/side PNGs total 50,266,630 bytes. Verify decoded frames, timing, and references before any retirement. No history retired.
- Final accounting after the supervisor exited measured 4,257,210,305 retained bytes globally, 46,191,363 bytes in Stage 11, and zero temporary bytes or active writers. Headroom under 4 GiB was 37,756,991 bytes. README remains frozen.
