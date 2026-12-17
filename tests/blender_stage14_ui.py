"""Foreground Blender check for chair recovery, playback and modal rollback."""

from pathlib import Path
import sys
import time
import traceback

import bpy

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from avatar_app import main
from avatar_app.blender.objects import scene_snapshot


assert not bpy.app.background, 'The chair workflow requires foreground Blender'
main.main()
window = bpy.context.window
scene = window.scene
area = next(item for item in window.screen.areas if item.type == 'VIEW_3D')
region = next(item for item in area.regions if item.type == 'WINDOW')
handle = main._state['avatar']
state = {'phase': 'missing', 'start': time.monotonic(), 'midpoint': False}


def advance(phase):
    state.update(phase=phase, start=time.monotonic())


def prompt(text):
    scene.avatar_prompt = text
    assert bpy.ops.avatar.prompt() == {'RUNNING_MODAL'}


def reviewed_chair():
    assert main._state['last_error'] is None, scene.avatar_status
    playback = main._state['recipe_playback']
    objects = scene_snapshot(scene).objects
    chair, = objects
    assert chair.kind == 'chair'
    assert playback.object_support.support.object_id == chair.object_id
    assert playback.object_support.support.object_version == chair.version
    assert 'pelvis.support' in playback.measurements[-1].active_contacts
    assert handle.rig.animation_data.action.session_uid == playback.action_uid
    return chair


def tick():
    try:
        assert time.monotonic() - state['start'] < 600, state['phase']
        with bpy.context.temp_override(window=window, screen=window.screen, area=area, region=region):
            phase = state['phase']
            if phase == 'missing':
                scene.avatar_prompt = 'Sit on the chair'
                try:
                    bpy.ops.avatar.prompt()
                except RuntimeError as error:
                    assert 'requested chair is unavailable' in str(error), error
                assert 'Add a chair' in scene.avatar_status
                assert scene_snapshot(scene).objects == ()
                prompt('Sit on a chair')
                advance('create')
            elif phase == 'create' and not main._state['busy']:
                state['chair'] = reviewed_chair()
                assert bpy.ops.avatar.play() == {'RUNNING_MODAL'}
                advance('play')
            elif phase == 'play':
                if scene.frame_start < scene.frame_current < scene.frame_end:
                    state['midpoint'] = True
                if not window.screen.is_animation_playing:
                    assert state['midpoint'] and scene.frame_current == scene.frame_end
                    scene.frame_set(scene.frame_start)
                    state['previous'] = handle.rig.animation_data.action
                    state['snapshot'] = scene_snapshot(scene)
                    prompt('Sit on the chair')
                    advance('candidate')
            elif phase == 'candidate' and handle.rig.animation_data.action != state['previous']:
                assert bpy.ops.avatar.cancel() == {'FINISHED'}
                advance('cancel')
            elif phase == 'cancel' and not main._state['busy']:
                assert handle.rig.animation_data.action == state['previous']
                assert scene_snapshot(scene) == state['snapshot']
                assert scene.frame_current == scene.frame_start
                prompt('Sit on the chair')
                advance('reuse')
            elif phase == 'reuse' and not main._state['busy']:
                assert reviewed_chair() == state['chair']
                assert scene_snapshot(scene) == state['snapshot']
                print('OBJECT_CHAIR_UI_PASSED', flush=True)
                bpy.ops.wm.quit_blender()
                return None
    except Exception:
        print('OBJECT_CHAIR_UI_FAILED', state['phase'], traceback.format_exc(), flush=True)
        bpy.ops.wm.quit_blender()
        return None
    return .08


bpy.app.timers.register(tick, first_interval=.2)
