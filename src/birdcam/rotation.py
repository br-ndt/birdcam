"""Per-camera rotation. It's a display concern only -- the backend records and streams in
native sensor orientation and the viewer applies the rotation -- so this just stores and
persists one of 0/90/180/270 and reports it over the API."""
import threading

from birdcam.config import CAMERAS, DEFAULT_ROTATION, camera_rotation_file

VALID_ROTATIONS = (0, 90, 180, 270)

_rotation_lock = threading.Lock()
_rotations = {camera["id"]: DEFAULT_ROTATION for camera in CAMERAS}


def load_rotation(camera_id=None):
    camera_id = _camera_id(camera_id)
    try:
        val = int(camera_rotation_file(camera_id).read_text().strip())
    except (OSError, ValueError):
        return
    if val in VALID_ROTATIONS:
        with _rotation_lock:
            _rotations[camera_id] = val


def get_rotation(camera_id=None):
    with _rotation_lock:
        return _rotations.get(_camera_id(camera_id), DEFAULT_ROTATION)


def _camera_id(camera_id):
    return camera_id if camera_id is not None else CAMERAS[0]["id"]


def set_rotation(deg, camera_id=None):
    """Set rotation to 0/90/180/270 (degrees clockwise). Persists across restarts."""
    deg = int(deg) % 360
    if deg not in VALID_ROTATIONS:
        raise ValueError("rotation must be 0, 90, 180, or 270")
    camera_id = _camera_id(camera_id)
    try:
        path = camera_rotation_file(camera_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(deg))
    except OSError as e:
        raise OSError(f"Could not persist rotation for camera {camera_id}: {e}") from e
    with _rotation_lock:
        _rotations[camera_id] = deg
    return deg
