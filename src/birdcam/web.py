"""Flask API for per-camera live streams, recording state, rotation, and clips."""
import shutil
from functools import wraps
from time import time

from flask import Flask, Response, abort, jsonify, request, send_from_directory

from birdcam import __version__ as VERSION
from birdcam import state, rotation, recording
from birdcam.config import (
    CAMERAS,
    CONFIG,
    HIGH_RES,
    LOW_RES,
    HEARTBEAT_TIMEOUT,
    STREAM_FPS,
    camera_capture_dir,
    camera_thumbnail_dir,
    get_camera,
)

app = Flask(__name__)


def require_token(f):
    """Accept bearer auth or query-token auth for MJPEG image sources."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        token = None
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            token = auth[7:]
        if not token:
            token = request.args.get("token")
        if not token or token != CONFIG["token"]:
            return jsonify({"error": "unauthorized"}), 401
        return f(*args, **kwargs)
    return wrapper


def requested_camera(camera_id=None):
    camera_id = camera_id or request.args.get("camera") or CAMERAS[0]["id"]
    try:
        return get_camera(camera_id)
    except KeyError:
        abort(404)


def camera_clip_path(camera, filename):
    if not recording.is_valid_clip_name(filename):
        abort(404)
    return camera_capture_dir(camera["id"]) / filename


@app.route("/health")
def health():
    return jsonify({"ok": True, "version": VERSION})


@app.route("/api/cameras")
@require_token
def api_cameras():
    return jsonify({
        "cameras": [
            {
                "id": camera["id"],
                "name": camera["name"],
                "stream_url": f"/stream.mjpg/{camera['id']}",
            }
            for camera in CAMERAS
        ]
    })


@app.route("/api/status")
@require_token
def api_status():
    camera = requested_camera()
    camera_id = camera["id"]
    capture_dir = camera_capture_dir(camera_id)
    s = state.get_state(camera_id)
    du = shutil.disk_usage(capture_dir)
    clips = list(capture_dir.glob("clip_*.mp4"))
    clip_bytes = 0
    for clip in clips:
        try:
            clip_bytes += clip.stat().st_size
        except OSError:
            pass
    return jsonify({
        "id": camera_id,
        "name": camera["name"],
        "version": VERSION,
        "uptime_seconds": int(time() - state.STARTED_AT),
        "recording": s["recording"],
        "recording_enabled": state.recording_enabled(camera_id),
        "recording_filename": s["recording_filename"],
        "recording_started_at": s["recording_started_at"],
        "last_motion_at": s["last_motion_at"],
        "last_frame_at": s["last_frame_at"],
        "stream_online": bool(s["last_frame_at"] and time() - s["last_frame_at"] < HEARTBEAT_TIMEOUT),
        "rotation": rotation.get_rotation(camera_id),
        "resolution": {"main": list(HIGH_RES), "lores": list(LOW_RES)},
        "stream_fps": STREAM_FPS,
        "clip_count": len(clips),
        "clip_bytes": clip_bytes,
        "disk_total_bytes": du.total,
        "disk_free_bytes": du.free,
    })


@app.route("/api/clips")
@require_token
def api_clips():
    camera_id = requested_camera()["id"]
    page = max(1, int(request.args.get("page", 1)))
    per_page = 20
    clips, total = recording.list_clips(page=page, per_page=per_page, camera_id=camera_id)
    return jsonify({
        "total": total,
        "page": page,
        "total_pages": (total + per_page - 1) // per_page,
        "clips": [
            {
                "name": name,
                "timestamp": dt.isoformat(),
                "display_time": dt.strftime("%Y-%m-%d %H:%M:%S"),
                "size_mb": round(size, 1),
            }
            for name, dt, size in clips
        ],
    })


@app.route("/clips/<filename>")
@require_token
def serve_clip(filename):
    camera = requested_camera()
    path = camera_clip_path(camera, filename)
    if not path.exists():
        abort(404)
    return send_from_directory(camera_capture_dir(camera["id"]).absolute(), filename)


@app.route("/api/clips/<filename>/thumbnail")
@require_token
def api_clip_thumbnail(filename):
    camera = requested_camera()
    clip_path = camera_clip_path(camera, filename)
    if not clip_path.exists():
        abort(404)
    thumb_name = clip_path.stem + ".jpg"
    thumb_dir = camera_thumbnail_dir(camera["id"])
    thumb_path = thumb_dir / thumb_name
    if not thumb_path.exists():
        if not recording.generate_thumbnail(clip_path, thumb_path):
            abort(500)
    return send_from_directory(thumb_dir.absolute(), thumb_name)


@app.route("/api/clips/<filename>", methods=["DELETE"])
@require_token
def api_delete_clip(filename):
    camera = requested_camera()
    target = camera_clip_path(camera, filename)
    if not target.exists():
        return jsonify({"error": "not found"}), 404
    target.unlink()
    thumb = camera_thumbnail_dir(camera["id"]) / (target.stem + ".jpg")
    if thumb.exists():
        thumb.unlink()
    print(f"deleted: {camera['id']}/{target.name}", flush=True)
    return jsonify({"deleted": [target.name]})


@app.route("/api/clips/batch_delete", methods=["POST"])
@require_token
def api_delete_clips_list():
    camera = requested_camera()
    data = request.get_json() or {}
    delete_list = data.get("delete", [])
    if not isinstance(delete_list, list):
        return jsonify({"error": "delete must be a list"}), 400
    capture_dir = camera_capture_dir(camera["id"])
    thumb_dir = camera_thumbnail_dir(camera["id"])
    deleted = []
    for name in delete_list:
        if not recording.is_valid_clip_name(name):
            continue
        target = capture_dir / name
        if not target.exists():
            continue
        target.unlink()
        thumb = thumb_dir / (target.stem + ".jpg")
        if thumb.exists():
            thumb.unlink()
        deleted.append(name)
    print(f"deleted list: {camera['id']}: {len(deleted)} clips", flush=True)
    return jsonify({"deleted": deleted})


@app.route("/api/clips/names")
@require_token
def api_clips_names():
    camera_id = requested_camera()["id"]
    clips, _ = recording.list_clips(page=1, per_page=999999999, camera_id=camera_id)
    return jsonify({"names": [name for name, _, _ in clips]})


@app.route("/api/rotation", methods=["GET"])
@require_token
def api_get_rotation():
    camera_id = requested_camera()["id"]
    return jsonify({"rotation": rotation.get_rotation(camera_id), "options": list(rotation.VALID_ROTATIONS)})


@app.route("/api/rotation", methods=["POST"])
@require_token
def api_set_rotation():
    camera_id = requested_camera()["id"]
    data = request.get_json(silent=True) or {}
    val = data.get("rotation", request.args.get("rotation"))
    if val is None:
        return jsonify({"error": "missing 'rotation'"}), 400
    try:
        deg = rotation.set_rotation(val, camera_id)
    except (ValueError, TypeError):
        return jsonify({"error": "rotation must be 0, 90, 180, or 270"}), 400
    return jsonify({"rotation": deg})


@app.route("/api/recording", methods=["GET"])
@require_token
def api_get_recording():
    camera_id = requested_camera()["id"]
    return jsonify({"recording_enabled": state.recording_enabled(camera_id)})


@app.route("/api/recording", methods=["POST"])
@require_token
def api_set_recording():
    camera_id = requested_camera()["id"]
    data = request.get_json(silent=True) or {}
    val = data.get("enabled", request.args.get("enabled"))
    if val is None:
        return jsonify({"error": "missing 'enabled'"}), 400
    if isinstance(val, str):
        v = val.strip().lower()
        if v in ("true", "1", "yes", "on"):
            enabled = True
        elif v in ("false", "0", "no", "off"):
            enabled = False
        else:
            return jsonify({"error": "enabled must be true or false"}), 400
    else:
        enabled = bool(val)
    enabled = state.set_recording_enabled(enabled, camera_id)
    print(f"recording {'enabled' if enabled else 'disabled'} via API for {camera_id}", flush=True)
    return jsonify({"recording_enabled": enabled})


def mjpeg_generator(camera_id):
    event = state.get_frame_event(camera_id)
    while True:
        event.wait(timeout=2)
        event.clear()
        frame = state.get_jpeg(camera_id)
        if frame is None:
            continue
        yield (b"--frame\r\n"
               b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n")


@app.route("/stream.mjpg")
@app.route("/stream.mjpg/<camera_id>")
@require_token
def stream(camera_id=None):
    camera_id = requested_camera(camera_id)["id"]
    return Response(mjpeg_generator(camera_id), mimetype="multipart/x-mixed-replace; boundary=frame")
