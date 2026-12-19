"""Recorder entrypoint: ingests each configured camera node over RTSP, runs motion detection,
records clips, and serves the camera-aware viewer API. Imports the ingest engine, NOT the camera
engine, so this process never needs picamera2/libcamera. Console script: `birdcam-recorder`."""
import threading

from birdcam import state, ingest
from birdcam.config import CAMERAS, PORT
from birdcam.rotation import load_rotation
from birdcam.web import app


def main():
    for camera in CAMERAS:
        load_rotation(camera["id"])
    state.load_recording_enabled()
    for camera in CAMERAS:
        threading.Thread(target=ingest.run, args=(camera,), daemon=True).start()
    threading.Thread(target=state.watchdog, daemon=True).start()
    app.run(host="0.0.0.0", port=PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
