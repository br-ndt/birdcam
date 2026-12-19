"""Configuration + on-disk paths, shared by every entrypoint. Loading happens at import:
the capture dirs are created, stale temporaries are swept, and the TOML config + token are
resolved (a missing token is fatal). Keep this import-light -- no cv2, flask, or picamera2 --
so the leanest entrypoint pulls only what it needs."""
import logging
import os
import re
from pathlib import Path

try:
    import tomllib
except ImportError:  # py < 3.11
    import tomli as tomllib

from birdcam import __version__ as VERSION  # noqa: F401  (re-exported for the API)

# quiet down Flask's request logging (harmless if Flask isn't loaded)
logging.getLogger("werkzeug").setLevel(logging.WARNING)

CAPTURE_DIR = Path("captures")
THUMB_DIR = CAPTURE_DIR / ".thumbnails"
TMP_DIR = CAPTURE_DIR / ".tmp"
ROTATION_FILE = CAPTURE_DIR / ".rotation"
RECORDING_FLAG_FILE = CAPTURE_DIR / ".recording_enabled"
DEFAULT_ROTATION = 0     # rotation is display-side; this is just the stored default

CONFIG_PATHS = [
    Path("/etc/birdcam/config.toml"),
    Path.home() / ".config/birdcam/config.toml",
    Path("birdcam.toml"),
]


def ensure_dirs():
    """Create the capture dirs and clear video/audio/clip temporaries orphaned by a previous
    crash or kill (including legacy .part files earlier versions wrote alongside clips)."""
    CAPTURE_DIR.mkdir(exist_ok=True)
    THUMB_DIR.mkdir(exist_ok=True)
    TMP_DIR.mkdir(exist_ok=True)
    for stale in list(TMP_DIR.iterdir()) + list(CAPTURE_DIR.glob("*.part")):
        try:
            stale.unlink()
        except OSError:
            pass


def load_config():
    """Load config from the first config file found, with env-var override for the token."""
    cfg = {"name": os.uname().nodename, "token": None}
    for path in CONFIG_PATHS:
        if path.exists():
            with open(path, "rb") as f:
                data = tomllib.load(f)
            cfg.update(data)
            print(f"loaded config from {path}")
            break
    env_token = os.environ.get("BIRDCAM_TOKEN")
    if env_token:
        cfg["token"] = env_token
    if not cfg["token"]:
        raise SystemExit(
            "No auth token configured. Set BIRDCAM_TOKEN env var or "
            "add `token = \"...\"` to /etc/birdcam/config.toml"
        )
    return cfg


ensure_dirs()
CONFIG = load_config()

def _load_cameras():
    configured = CONFIG.get("cameras")
    if configured is None:
        configured = [{
            "id": "default",
            "name": CONFIG["name"],
            "rtsp_main": CONFIG.get("rtsp_main", ""),
            "rtsp_audio": CONFIG.get("rtsp_audio", ""),
        }]
    if not isinstance(configured, list) or not configured:
        raise SystemExit("`cameras` must be a non-empty array of camera tables")

    cameras = []
    seen = set()
    for index, item in enumerate(configured):
        if not isinstance(item, dict):
            raise SystemExit(f"`cameras` entry {index + 1} must be a table")
        camera_id = item.get("id")
        name = item.get("name")
        rtsp_main = item.get("rtsp_main", "")
        rtsp_audio = item.get("rtsp_audio", "")
        if not isinstance(camera_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", camera_id):
            raise SystemExit(f"`cameras` entry {index + 1} needs a lowercase id using letters, numbers, _ or -")
        if camera_id in seen:
            raise SystemExit(f"Duplicate camera id: {camera_id}")
        if not isinstance(name, str) or not name.strip():
            raise SystemExit(f"`cameras.{camera_id}` needs a non-empty name")
        if not isinstance(rtsp_main, str) or not rtsp_main:
            raise SystemExit(f"`cameras.{camera_id}` needs rtsp_main")
        if not isinstance(rtsp_audio, str):
            raise SystemExit(f"`cameras.{camera_id}` rtsp_audio must be a string")
        seen.add(camera_id)
        cameras.append({
            "id": camera_id,
            "name": name.strip(),
            "rtsp_main": rtsp_main,
            "rtsp_audio": rtsp_audio,
        })
    return cameras


CAMERAS = _load_cameras()
CAMERAS_BY_ID = {camera["id"]: camera for camera in CAMERAS}


def get_camera(camera_id):
    """Return a configured camera or raise KeyError for unknown ids."""
    return CAMERAS_BY_ID[camera_id]


def _resolve_camera_id(camera_id):
    return camera_id if camera_id is not None else CAMERAS[0]["id"]


def camera_capture_dir(camera_id):
    """Keep the original single-camera files in place for the first configured camera."""
    camera_id = _resolve_camera_id(camera_id)
    if camera_id == CAMERAS[0]["id"]:
        path = CAPTURE_DIR
    else:
        path = CAPTURE_DIR / camera_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def camera_thumbnail_dir(camera_id):
    path = camera_capture_dir(camera_id) / ".thumbnails"
    path.mkdir(parents=True, exist_ok=True)
    return path


def camera_segment_dir(camera_id):
    camera_id = _resolve_camera_id(camera_id)
    if camera_id == CAMERAS[0]["id"]:
        return TMP_DIR / "seg"
    return TMP_DIR / camera_id / "seg"


def camera_recording_flag(camera_id):
    camera_id = _resolve_camera_id(camera_id)
    if camera_id == CAMERAS[0]["id"]:
        return RECORDING_FLAG_FILE
    return camera_capture_dir(camera_id) / ".recording_enabled"


def camera_rotation_file(camera_id):
    camera_id = _resolve_camera_id(camera_id)
    if camera_id == CAMERAS[0]["id"]:
        return ROTATION_FILE
    return camera_capture_dir(camera_id) / ".rotation"


# --- capture / detection (shared) ---
LOW_RES             = tuple(CONFIG.get("low_res", (640, 480)))
HIGH_RES            = tuple(CONFIG.get("high_res", (1920, 1080)))
FPS                 = CONFIG.get("fps", 30)
MOTION_THRESHOLD    = CONFIG.get("motion_threshold", 5000)
QUIET_SECONDS       = CONFIG.get("quiet_seconds", 3)
MAX_CLIP_SECONDS    = CONFIG.get("max_clip_seconds", 120)
RECORD_COOLDOWN     = CONFIG.get("record_cooldown", 5)

# --- web + housekeeping (shared) ---
PORT                = CONFIG.get("port", 5000)
STREAM_FPS          = CONFIG.get("stream_fps", 10)
STREAM_QUALITY      = CONFIG.get("stream_quality", 80)
THUMB_WIDTH         = CONFIG.get("thumb_width", 320)
HEARTBEAT_TIMEOUT   = CONFIG.get("heartbeat_timeout", 30)
MIN_FREE_MB         = CONFIG.get("min_free_mb", 500)
RETENTION_TARGET_MB = CONFIG.get("retention_target_mb", 1000)

# --- standalone (camera) only ---
MIC_DEVICE          = CONFIG.get("mic_device", "plughw:2,0")
LENS_POSITION       = CONFIG.get("lens_position", 1.4)
VIDEO_BITRATE       = CONFIG.get("video_bitrate", "4M")   # H264Encoder bitrate; "4M"/"4000k"/int
RECORD_AUDIO        = CONFIG.get("record_audio", True)    # false -> video-only (skips the mic probe)

# --- recorder (RTSP ingest) only ---
RTSP_MAIN   = CAMERAS[0]["rtsp_main"]
RTSP_AUDIO  = CAMERAS[0]["rtsp_audio"]
RTSP_DETECT = CONFIG.get("rtsp_detect", "")   # DEPRECATED: the recorder now tees one local decode for motion
                                              # instead of pulling a second node substream. Unused; kept so an
                                              # old config doesn't error. You can drop cam-lo on the node.

# Single-pull tee / segment ring (recorder). The node's stream is pulled ONCE; ffmpeg copies it to
# rolling segments (audio muxed in, re-encoded) and simultaneously decodes a scaled tap for motion.
# A motion event keeps the segments overlapping it (pre-roll is free) and concatenates them with -c copy.
SEGMENT_SECONDS = CONFIG.get("segment_seconds", 4)    # target segment length; real cuts land on keyframes
RING_SECONDS    = CONFIG.get("ring_seconds", 120)     # how much rolling pre-roll buffer to retain on disk
PREROLL_SECONDS = CONFIG.get("preroll_seconds", 5)    # lead-in included before motion start in a saved clip
AV_OFFSET       = CONFIG.get("av_offset", 0.0)        # seconds; maps to ffmpeg -itsoffset on the audio input
                                                      # (+ve delays audio) to dial out any constant A/V skew