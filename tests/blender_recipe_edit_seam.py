"""Check that a rejected append seam restores an already committed preview."""

from dataclasses import replace
from pathlib import Path
import sys

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT)]
from avatar_app.blender.motion import build_action_frames
from avatar_app.blender.rig_profile import capture_motion_state
from avatar_app.movement_library import contracts as c
from avatar_app.movement_library.edits import compare_motion
from tools.artifact_store import open_preview


def main(path):
    handle = open_preview(path)
    profile = c.loads(c.AvatarProfile, (path / 'profile.json').read_text(encoding='utf-8'))
    motion = c.loads(c.ExecutableMotion, (path / 'executable.json').read_text(encoding='utf-8'))
    scene, rig = handle.scene, handle.rig
    scene.frame_set(25)
    action = rig.animation_data.action
    before = capture_motion_state(handle, profile, revision=motion.entry_snapshot.revision)
    seen = []

    def incompatible_continuation(measured):
        seen.append(measured)
        transform = measured.root_transform
        offset = (transform.position[0] + .1, *transform.position[1:])
        wrong_entry = replace(measured, root_transform=replace(transform, position=offset))
        return replace(motion, entry_snapshot=wrong_entry)

    try:
        for _ in build_action_frames(handle, motion, profile=profile, from_start=True,
                                     continuations=(incompatible_continuation,)):
            pass
    except c.MotionContractError as exc:
        assert exc.code == 'ENTRY_MISMATCH' and 'exact measured exit' in str(exc), exc.to_dict()
    else:
        raise AssertionError('The continuation accepted a shifted measured exit')
    assert len(seen) == 1 and scene.frame_current == 25 and rig.animation_data.action == action
    after = capture_motion_state(handle, profile, revision=motion.entry_snapshot.revision)
    print('STAGE11_REJECTED_SEAM_ROLLBACK', compare_motion((before,), (after,), profile), flush=True)


if __name__ == '__main__':
    main(Path(sys.argv[-1]).resolve())
