"""Shared per-camera runtime state for the web app and capture engines."""
import logging
import os
import threading
from time import sleep, time

from birdcam.config import (
    CAMERAS,
    HEARTBEAT_TIMEOUT,
    camera_recording_flag,
)

STARTED_AT = time()
_DEFAULT_CAMERA_ID = CAMERAS[0]["id"]

_state_lock = threading.Lock()
_camera_states = {
    camera["id"]: {
        "recording": False,
        "recording_filename": None,
        "recording_started_at": None,
        "last_motion_at": None,
        "last_frame_at": None,
    }
    for camera in CAMERAS
}

_frame_locks = {camera["id"]: threading.Lock() for camera in CAMERAS}
_latest_jpegs = {camera["id"]: None for camera in CAMERAS}
_frame_events = {camera["id"]: threading.Event() for camera in CAMERAS}

_recording_lock = threading.Lock()
_recording_enabled = {camera["id"]: True for camera in CAMERAS}
_last_loop_at = {camera["id"]: time() for camera in CAMERAS}


def _camera_id(camera_id=None):
    return camera_id if camera_id is not None else _DEFAULT_CAMERA_ID


def set_jpeg(buf, camera_id=None):
    camera_id = _camera_id(camera_id)
    with _frame_locks[camera_id]:
        _latest_jpegs[camera_id] = buf
    _frame_events[camera_id].set()


def get_jpeg(camera_id=None):
    camera_id = _camera_id(camera_id)
    with _frame_locks[camera_id]:
        return _latest_jpegs[camera_id]


def get_frame_event(camera_id=None):
    return _frame_events[_camera_id(camera_id)]


def set_state(camera_id=None, **kwargs):
    with _state_lock:
        _camera_states[_camera_id(camera_id)].update(kwargs)


def get_state(camera_id=None):
    with _state_lock:
        return dict(_camera_states[_camera_id(camera_id)])


def load_recording_enabled(camera_id=None):
    ids = [camera_id] if camera_id is not None else list(_recording_enabled)
    for current_id in ids:
        try:
            enabled = camera_recording_flag(current_id).read_text().strip() != "0"
        except FileNotFoundError:
            enabled = True
        except OSError:
            logging.exception("Could not read recording switch for camera %s", current_id)
            continue
        with _recording_lock:
            _recording_enabled[current_id] = enabled


def recording_enabled(camera_id=None):
    with _recording_lock:
        return _recording_enabled[_camera_id(camera_id)]


def set_recording_enabled(enabled, camera_id=None):
    camera_id = _camera_id(camera_id)
    enabled = bool(enabled)
    try:
        flag = camera_recording_flag(camera_id)
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text("1" if enabled else "0")
    except OSError as e:
        raise OSError(f"Could not persist recording switch for camera {camera_id}: {e}") from e
    with _recording_lock:
        _recording_enabled[camera_id] = enabled
    return enabled


def worker_beat(camera_id=None):
    camera_id = _camera_id(camera_id)
    _last_loop_at[camera_id] = time()


def beat(camera_id=None):
    camera_id = _camera_id(camera_id)
    now = time()
    _last_loop_at[camera_id] = now
    with _state_lock:
        _camera_states[camera_id]["last_frame_at"] = now


def watchdog():
    """Restart the service if any configured capture loop stops delivering frames."""
    while True:
        sleep(HEARTBEAT_TIMEOUT / 2)
        now = time()
        for camera_id, last_loop_at in _last_loop_at.items():
            stalled = now - last_loop_at
            if stalled > HEARTBEAT_TIMEOUT:
                print(
                    f"WATCHDOG: {camera_id} capture loop stalled {stalled:.0f}s, "
                    "exiting for restart",
                    flush=True,
                )
                os._exit(1)
