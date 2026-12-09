"""Shared fixtures: labelled cam-LL frames from Sophie's recordings (see make_fixtures.py).

Frames are the camera image only, grayscale, downscaled 2x, so pixel numbers here are
half the native ones (≈9.2 px/mm instead of ≈18.5).
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from lightfall_endstation_7011.exchange.vision import Roi

FIXTURES = Path(__file__).parent / "fixtures"

# ROIs for these recordings, as fractions of the camera image.
DOCK_EDGE_ROI = Roi(0.77, 0.12, 0.98, 0.55)  # LL body edges, right of the grabber
FACE_BAND_ROI = Roi(0.0, 0.15, 0.98, 0.35)  # holder face: screw heads and holes
COLLAR_ROI = Roi(0.21, 0.75, 0.63, 0.85)  # where the collar appears at grab height
COLLAR_REF_ROI = Roi(0.21, 0.65, 0.63, 0.75)  # band just above it, for normalization


@pytest.fixture(scope="session")
def frames() -> dict[str, np.ndarray]:
    with np.load(FIXTURES / "ll_frames.npz") as data:
        return {k: data[k] for k in data.files}


@pytest.fixture(scope="session")
def labels() -> dict[str, dict]:
    return json.loads((FIXTURES / "ll_frames.json").read_text())
