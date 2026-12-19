"""Recorder ingest engine: single-pull tee with a rolling segment ring.

The node's stream is pulled exactly ONCE. A single ffmpeg per node decodes that stream one time
and produces two outputs at once:

  1. a rolling ring of short segments on local disk -- the node's H.264 copied verbatim (no
     re-encode) with the node's audio muxed in alongside it, so each segment already carries
     synced A/V the way the user asked: pitch A+V at the recorder, let the recorder mux.
  2. a scaled raw-video tap piped to this process for motion detection (the decode the Pi 5 does
     cheaply, replacing the old second RTSP pull and the cam-lo node substream).

A motion event simply *keeps* the segments that overlap it -- which means pre-roll before the
motion started is free, because those segments are already on disk -- and concatenates them with
`-c copy` into the final clip. Old segments outside the ring are pruned continuously.

This replaces the previous design (OpenCV detect pull + a separate record ffmpeg pull + an audio
sidecar pull, muxed at finalize), which opened multiple connections to the node and muxed audio
after the fact. Everything from a finished mp4 onward (thumbnail, retention, listing) is unchanged
and still lives in recording.py. No picamera2.
"""
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from time import sleep, time

import cv2
import numpy as np

from birdcam import state, recording
from birdcam.motion import detect_motion
from birdcam.config import (
    CAMERAS, LOW_RES, STREAM_FPS, STREAM_QUALITY, MOTION_THRESHOLD,
    QUIET_SECONDS, MAX_CLIP_SECONDS, RECORD_COOLDOWN, MIN_FREE_MB,
    SEGMENT_SECONDS, RING_SECONDS, PREROLL_SECONDS, AV_OFFSET,
    camera_capture_dir, camera_segment_dir,
)

DETECT_W, DETECT_H = LOW_RES
FRAME_BYTES = DETECT_W * DETECT_H * 3
RTSP_TIMEOUT_US = 5_000_000


# --------------------------------------------------------------------------- ffmpeg

def _build_cmd(record_enabled, camera):
    """One ffmpeg, one decode of the node stream.

    record_enabled -> segment ring (video copied + audio re-encoded AAC, muxed) PLUS the detector
    tap. Not enabled -> just the detector tap, so the live view keeps working with no disk writes.
    The audio input carries -itsoffset AV_OFFSET so a constant A/V skew can be tuned out of config.
    Audio is re-encoded (not copied) on purpose: MediaMTX's live RTSP timestamps start negative and
    a stream-copy drops packets on that basis; re-encoding regenerates clean timestamps. Trivial CPU
    on the Pi 5, never on the node.
    """
    rtsp_main = camera["rtsp_main"]
    rtsp_audio = camera["rtsp_audio"]
    seg_dir = camera_segment_dir(camera["id"])
    cmd = ["ffmpeg", "-loglevel", "error", "-nostdin",
           "-rtsp_transport", "tcp", "-timeout", str(RTSP_TIMEOUT_US), "-i", rtsp_main]
    if record_enabled and rtsp_audio:
        cmd += ["-itsoffset", str(AV_OFFSET), "-rtsp_transport", "tcp",
                "-timeout", str(RTSP_TIMEOUT_US), "-i", rtsp_audio]

    if record_enabled:
        seg = ["-map", "0:v:0"]
        if rtsp_audio:
            seg += ["-map", "1:a:0", "-c:a", "aac", "-b:a", "128k"]
        seg += ["-c:v", "copy",
                "-f", "segment", "-segment_time", str(SEGMENT_SECONDS),
                "-reset_timestamps", "1", str(seg_dir / "seg_%05d.mp4")]
        cmd += seg

    # detector tap: scaled raw bgr24 frames on stdout (always present, in both modes)
    cmd += ["-map", "0:v:0", "-an", "-s", f"{DETECT_W}x{DETECT_H}",
            "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    return cmd


def _read_frame(stdout):
    """Read exactly one raw bgr24 frame from the tap, or None at end-of-stream."""
    buf = bytearray()
    while len(buf) < FRAME_BYTES:
        chunk = stdout.read(FRAME_BYTES - len(buf))
        if not chunk:
            return None
        buf += chunk
    return np.frombuffer(bytes(buf), np.uint8).reshape((DETECT_H, DETECT_W, 3))


# --------------------------------------------------------------------------- segment ring

def _reset_seg_dir(seg_dir):
    seg_dir.mkdir(parents=True, exist_ok=True)
    for p in seg_dir.glob("seg_*.mp4"):
        try:
            p.unlink()
        except OSError:
            pass
    for pattern in ("*.part", "*.concat.txt"):
        for p in seg_dir.parent.glob(pattern):
            try:
                p.unlink()
            except OSError:
                pass


def _scan_segments(seg_times, seg_dir):
    """List the ring as ordered records: {idx, path, start, end}. `start` is when we first observed
    the file appear (sub-second, good enough given whole-second pre-roll margins); `end` is the next
    segment's start, or None for the segment ffmpeg is still writing. A segment is COMPLETE iff a
    newer one exists (end is not None) -- only complete segments are ever assembled or pruned."""
    found = []
    for p in seg_dir.glob("seg_*.mp4"):
        try:
            idx = int(p.stem.split("_")[1])
        except (IndexError, ValueError):
            continue
        if p not in seg_times:
            seg_times[p] = time()          # observed appearance == segment start
        found.append((idx, p))
    found.sort()
    segs = []
    for i, (idx, p) in enumerate(found):
        end = seg_times[found[i + 1][1]] if i + 1 < len(found) else None
        segs.append({"idx": idx, "path": p, "start": seg_times[p], "end": end})
    return segs


def _prune_ring(segs, keep_floor):
    """Delete COMPLETE segments that ended before keep_floor (outside the ring / no longer needed)."""
    for s in segs:
        if s["end"] is not None and s["end"] < keep_floor:
            try:
                s["path"].unlink()
            except OSError:
                pass


def _segments_for_window(segs, w0, w1):
    """Complete segments overlapping [w0, w1], in order. seg covers [start, end); it overlaps when
    start < w1 and end > w0."""
    return [s for s in segs
            if s["end"] is not None and s["start"] < w1 and s["end"] > w0]


def _assemble(seg_paths, final_path, camera_id):
    """Concatenate the kept segments (-c copy) into a working mp4, then hand it to the shared
    finaliser (thumbnail + atomic rename). Runs on a background thread so detection never stalls."""
    stem = Path(final_path).stem
    tmp_dir = camera_segment_dir(camera_id).parent
    listfile = tmp_dir / f"{stem}.concat.txt"
    working = tmp_dir / f"{stem}.part"
    try:
        listfile.write_text("".join(f"file '{p.resolve()}'\n" for p in seg_paths))
        rc = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
             "-i", str(listfile), "-c", "copy", "-f", "mp4", str(working)],
        ).returncode
        if rc != 0:
            print(f"ingest: concat failed ({rc}) for {Path(final_path).name}; discarding", flush=True)
            recording._cleanup(working)
            return
        recording.finalize_clip(str(working), final_path, camera_id)
    except OSError as e:
        print(f"ingest: assemble error for {Path(final_path).name}: {e!r}", flush=True)
        recording._cleanup(working)
    finally:
        recording._cleanup(listfile)


# --------------------------------------------------------------------------- detect + record loop

def _run_tap(proc, record_enabled, camera):
    """Drive motion, the live view, and (when record_enabled) the segment ring off one raw tap.

    Returns when the tap ends (ffmpeg died / RTSP dropped) or the recording master switch flips,
    so the caller can relaunch ffmpeg in the right mode. Any pending clip is flushed synchronously
    before returning, because relaunch wipes the ring.
    """
    stdout = proc.stdout
    camera_id = camera["id"]
    seg_dir = camera_segment_dir(camera_id)
    prev_frame = None
    last_stream_update = 0.0
    seg_times = {}            # path -> observed start time, persisted across this tap's lifetime

    event_active = False
    event_start = 0.0
    last_motion_at = 0.0
    cooldown_until = 0.0
    pending = []             # list of {w0, w1, close_idx, clip} awaiting their last segment to finalise
    assemblers = []

    def close_event(now, segs):
        nonlocal event_active
        close_idx = max((s["idx"] for s in segs), default=-1)
        ts = datetime.fromtimestamp(event_start).strftime("%Y%m%d_%H%M%S")
        pending.append({
            "w0": event_start - PREROLL_SECONDS,
            "w1": now,
            "close_idx": close_idx,                       # clip is ready once a newer segment exists
            "clip": str(camera_capture_dir(camera_id) / f"clip_{ts}.mp4"),
        })
        event_active = False
        state.set_state(camera_id, recording=False, recording_filename=None, recording_started_at=None)

    def flush_pending(segs, block):
        """Assemble any pending clips whose closing segment is now complete. block=True forces all
        of them through synchronously (used right before we tear the ring down)."""
        still = []
        for ev in pending:
            ready = block or any(s["idx"] > ev["close_idx"] for s in segs)
            if not ready:
                still.append(ev)
                continue
            paths = [s["path"] for s in _segments_for_window(segs, ev["w0"], ev["w1"])]
            if not paths:
                print(f"ingest: no segments for {Path(ev['clip']).name}; discarding", flush=True)
                continue
            if block:
                _assemble(paths, ev["clip"], camera_id)
            else:
                assembler = threading.Thread(
                    target=_assemble,
                    args=(paths, ev["clip"], camera_id),
                    daemon=True,
                )
                assembler.start()
                assemblers.append(assembler)
        pending[:] = still

    while True:
        if state.recording_enabled(camera_id) != record_enabled:
            break                                          # mode changed; relaunch in the new mode

        frame = _read_frame(stdout)
        if frame is None:
            print("ingest: tap ended", flush=True)
            break

        try:
            state.beat(camera_id)
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            motion_pixels, prev_frame = detect_motion(prev_frame, gray)
            motion = motion_pixels > MOTION_THRESHOLD
            now = time()

            if motion:
                state.set_state(camera_id, last_motion_at=now)

            if now - last_stream_update > 1.0 / STREAM_FPS:
                ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, STREAM_QUALITY])
                if ok:
                    state.set_jpeg(buf.tobytes(), camera_id)
                last_stream_update = now

            if not record_enabled:
                continue                                   # live view + motion only; no ring

            segs = _scan_segments(seg_times, seg_dir)

            if event_active:
                if motion:
                    last_motion_at = now
                quiet_for = now - last_motion_at
                recorded_for = now - event_start
                if quiet_for >= QUIET_SECONDS or recorded_for >= MAX_CLIP_SECONDS:
                    reason = "max length" if recorded_for >= MAX_CLIP_SECONDS else "quiet"
                    print(f"event closed ({reason}, {recorded_for:.1f}s)", flush=True)
                    close_event(now, segs)
                    cooldown_until = now + RECORD_COOLDOWN
            elif motion and now >= cooldown_until:
                free = recording.free_mb(camera_id)
                if free < MIN_FREE_MB:
                    free = recording.enforce_retention(camera_id)
                if free < MIN_FREE_MB:
                    print(f"low disk: {free:.0f} MB free, not starting event", flush=True)
                    cooldown_until = now + RECORD_COOLDOWN
                else:
                    event_active = True
                    event_start = now
                    last_motion_at = now
                    ts = datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
                    state.set_state(camera_id, recording=True, recording_filename=f"clip_{ts}.mp4",
                                    recording_started_at=now)
                    print(f"motion: {motion_pixels} px, event started -> clip_{ts}.mp4", flush=True)

            flush_pending(segs, block=False)

            keep_floor = now - RING_SECONDS
            if event_active:
                keep_floor = min(keep_floor, event_start - PREROLL_SECONDS)
            for ev in pending:
                keep_floor = min(keep_floor, ev["w0"])     # never prune a pending clip's segments
            _prune_ring(segs, keep_floor)

        except Exception as e:
            print(f"ingest iteration error: {e!r}", flush=True)

    # leaving this tap: assemble whatever is in flight before the ring is wiped on relaunch
    if record_enabled:
        segs = _scan_segments(seg_times, seg_dir)
        if event_active:
            close_event(time(), segs)
        flush_pending(segs, block=True)
        for assembler in assemblers:
            assembler.join()


def run(camera=None):
    """Launch ffmpeg, run the tap, and relaunch on death (RTSP drop) or a recording-switch flip.
    Each launch starts from a clean ring so a stale or differently-encoded segment can't leak in."""
    camera = camera or CAMERAS[0]
    camera_id = camera["id"]
    if not camera["rtsp_main"]:
        raise SystemExit(
            "recorder needs rtsp_main in /etc/birdcam/config.toml "
            "(e.g. rtsp_main = \"rtsp://sarkos:8554/cam\")"
        )
    seg_dir = camera_segment_dir(camera_id)
    print(f"ingest: camera={camera['name']} pull={camera['rtsp_main']}  "
          f"audio={camera['rtsp_audio'] or '(none)'}  "
          f"detect={DETECT_W}x{DETECT_H}  segs={SEGMENT_SECONDS}s ring={RING_SECONDS}s", flush=True)
    while True:
        state.worker_beat(camera_id)
        record_enabled = state.recording_enabled(camera_id)
        _reset_seg_dir(seg_dir)
        try:
            proc = subprocess.Popen(_build_cmd(record_enabled, camera),
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL, bufsize=0)
        except OSError as e:
            print(f"ingest: cannot start ffmpeg: {e!r}; retrying in 2s", flush=True)
            sleep(2)
            continue
        try:
            _run_tap(proc, record_enabled, camera)
        finally:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        sleep(1)