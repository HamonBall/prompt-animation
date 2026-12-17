# Handoff — Stage 14 object interaction

Updated 2026-12-17 at HEAD `5066ecc`. Complete for the validated scope.
[Assignment](../14-object-interaction.md) · [Receipt](../receipts/14.md).
Stage 08 remains paused. Stage 15 awaits explicit assignment.

## Done

- Versioned chair and table support, full-prop collision and between-frame
  checks, transactional publication, stale binding rejection and rollback.
- Native Demo and Mixamo table approaches passed with a head turn and a
  maximum palm gap of 0.800 mm. Each covered 169 poses and 168 intervals.
- Demo and Mixamo seated head turns preserved the exact support anchors.
  A Demo whole-motion slowdown preserved the object and matched anchors
  and expanded its 150-frame chair action to 299 frames.
- All seven chair pilots, the four existing seat/floor regressions, the
  88 affected Python checks and the default-avatar foreground UI passed.
- Reviewed 1,040 frames in each of two views across six v2 cases. The
  interrupted matrix recovered only the missing Mixamo table render
  using its saved motion and reclaimed two stale writer locks.
- The [review index](../../../artifacts/stages/14/matrix-review-index.json)
  binds all six manual inspections to the exact action and media hashes.
  The [closure job](../../../artifacts/maintenance/jobs/stage14-media-close/report.json)
  verified the saved evidence, passed review and completed storage checks.

## Scope and storage

- Validated standing chair sits on horizontal seats, including the 0.49 m
  offset fixture, right-palm table support and seated head continuations.
  The stage requires a compatible approach and reviewed static geometry.
- Final retained total was 4,269,294,914 bytes, with 25,672,382 bytes of
  global headroom, zero temporary bytes and zero writer leases.
  Stage 14 retained 11,277,506 bytes. All shared assets were reused.
- No active evidence job remains. The wide Demo pilot is retained as a
  framing diagnostic. README updates remain deferred.
