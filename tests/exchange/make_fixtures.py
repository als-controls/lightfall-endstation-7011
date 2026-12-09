"""Regenerate tests/exchange/fixtures/ll_frames.npz from the cam-LL screen recordings.

The recordings (Sophie, 2026-12) are screen captures: the camera image fills the left
~57 % of each frame and the BCS Motor Display panel the rest. We keep only the camera
image, in grayscale, downscaled 2x, for a handful of labelled moments.

    python tests/exchange/make_fixtures.py <dir containing the three .mp4 files>
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

CAMERA_WIDTH_FRACTION = 0.57
OUT = Path(__file__).parent / "fixtures"

VIDEOS = {
    "retrieve_pos1": "Retrieve from LL pos1.mp4",
    "put_pos2": "Putting into LL pos2.mp4",
    "move_2to1": "Moving sample from pos2 to pos1.mp4",
}

# (video, time s, label, facts read off the Motor Display panel)
MOMENTS = [
    ("retrieve_pos1", 10, "v1_approach", {"gripper": "open", "contact": False}),
    ("retrieve_pos1", 18, "v1_contact_open", {"gripper": "open", "contact": True, "grabber_z": 28.0}),
    ("retrieve_pos1", 22, "v1_closed", {"gripper": "closed", "contact": True, "grabber_z": 28.0}),
    ("retrieve_pos1", 32, "v1_extracting", {"gripper": "closed", "contact": True}),
    ("retrieve_pos1", 50, "v1_parked", {"gripper": "closed", "contact": False}),
    ("put_pos2", 9, "v2_z146.0", {"ll_z": 146.0}),
    ("put_pos2", 13, "v2_z145.0", {"ll_z": 145.0}),
    ("put_pos2", 17, "v2_z144.8", {"ll_z": 144.8}),
    ("put_pos2", 21, "v2_z144.6", {"ll_z": 144.6}),
    ("put_pos2", 70, "v2_closed", {"gripper": "closed", "grabber_z": 27.81}),
    ("put_pos2", 78, "v2_released", {"gripper": "open", "grabber_z": 27.81}),
    ("move_2to1", 5, "v3_pos2", {"ll_z": 144.6, "slot": "pos2"}),
    ("move_2to1", 70, "v3_pos1", {"ll_z": 132.0, "slot": "pos1"}),
    ("move_2to1", 34, "v3_open", {"gripper": "open", "grabber_z": 28.0}),
    ("move_2to1", 38, "v3_closed", {"gripper": "closed", "grabber_z": 28.0}),
]


def grab(path: Path, t: float) -> np.ndarray:
    w, h = map(int, subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True).stdout.split(","))
    cw = int(w * CAMERA_WIDTH_FRACTION) // 2 * 2
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1",
         "-vf", f"crop={cw}:{h // 2 * 2}:0:0,scale=iw/2:ih/2,format=gray",
         "-f", "rawvideo", "-"],
        capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, cw // 2)


def main(src: str) -> None:
    OUT.mkdir(exist_ok=True)
    frames, labels = {}, {}
    for video, t, label, facts in MOMENTS:
        frames[label] = grab(Path(src) / VIDEOS[video], t)
        labels[label] = {"video": VIDEOS[video], "t": t, **facts}
    np.savez_compressed(OUT / "ll_frames.npz", **frames)
    (OUT / "ll_frames.json").write_text(json.dumps(labels, indent=2) + "\n")
    print({k: v.shape for k, v in frames.items()})


if __name__ == "__main__":
    main(sys.argv[1])
