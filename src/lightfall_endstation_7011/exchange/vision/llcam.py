"""Measurements on the Load Lock Cam (cam-LL) in its 2026-12-17 pose.

Each function here turns one deskewed grayscale frame into a number with a validity
flag. The numbers were chosen and calibrated on the frames of the 2026-12-17 hole 1
grab and extraction (``~/lightfall/exchange_data/2026-12-17``), so they assume that
camera pose and exposure. :func:`camera_check` compares a fixed part of the chamber with
a reference and reports when that assumption no longer holds; callers must then treat
every reading as invalid.

What the camera sees, side-on, with the dock at a face exchange angle:

- the dock body, dark, with a sharp lit **underside edge** (y ≈ 844 at rest);
- the peg hanging below it: a short washer stack, then the **flange**, whose lit rim
  reads as a ~12–15 px bright run on the **pin axis**; the pin itself is lit copper
  (≈180–200) once it is out of the dock;
- the grabber below: a dark centre post and two thin **prongs**. Closing the gripper
  pulls the left prong ~8 px inward and raises a dark collar.

Coordinates are full-frame pixels after deskewing (rotate 4.25° about (1150, 900)).
Vertical scale 14.5 px/mm (prong top vs grabber readback, 0.09 mm rms); horizontal
-19.96 px/mm for LL Z (dock moves to +x when LL Z decreases).
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any

import numpy as np

from lightfall_endstation_7011.exchange.vision.profile import profile_shift


@dataclass(frozen=True)
class LLCamGeometry:
    """Pose-specific constants for cam-LL. Re-derive them if the camera moves."""

    frame_shape: tuple[int, int] = (1536, 2304)  # rows, cols
    deskew_deg: float = 4.25
    deskew_center: tuple[float, float] = (1150.0, 900.0)

    v_px_per_mm: float = 14.5    # grabber / dock vertical motion
    h_px_per_mm: float = -19.96  # dock horizontal motion per mm of LL Z

    # Dock underside: strongest dark->bright edge in this band, right of the axis.
    dock_band_x: tuple[int, int] = (1300, 1500)
    dock_search_y: tuple[int, int] = (760, 960)
    dock_min_strength: float = 8.0
    # Above the grabber axis: dark when the dock is over the axis, bright when clear.
    above_axis_x: tuple[int, int] = (1100, 1250)
    above_axis_y: tuple[int, int] = (760, 835)
    clear_above: float = 40.0
    over_below: float = 20.0

    # Pin axis (the peg's pin and flange rim, lit) and what counts as lit there.
    pin_band_x: tuple[int, int] = (1165, 1190)
    lit: float = 140.0
    bore_bottom_y: int = 1180
    attach_px: float = 6.0       # a run starting this close to the dock touches it
    rest_offset_px: float = 18.3  # flange top - dock underside with the pin fully in
    rim_max_px: int = 30         # a flange rim run is shorter than this
    released_min_px: int = 60    # a released pin shows as a long detached run
    # The pin's rounded tip is not lit: with the tip just at the dock underside the lit
    # run starts ~19 px (1.3 mm) below it (2026-12-17, grabber 10.10 -> 9.15 mm).
    tip_dome_px: float = 19.0
    released_margin_px: float = 8.0

    # Left prong: x-centroid of darkness in this window.
    prong_search_x: tuple[int, int] = (1030, 1100)
    prong_open_max_x: float = 1059.5
    prong_closed_min_x: float = 1062.5
    # Prong top row vs grabber Z: y = intercept - slope * z, per gripper state.
    # Open: 18 approach frames, 23.0-30.35 mm; closed: 19 extraction frames, 15.8-28.85
    # mm. Both 0.08 mm rms. Near the top the prong merges with the flange stack, so a top
    # closer than prong_min_below_dock_px to the dock is not reported.
    prong_top_open: tuple[float, float] = (1269.1, 13.127)
    prong_top_closed: tuple[float, float] = (1270.9, 14.421)
    prong_min_below_dock_px: float = 10.0
    prong_top_window_px: float = 20.0  # ±1.4 mm: beyond it, report no top

    # Seating (approach, gripper open): the rising grabber covers the flange rim.
    rim_free_px: int = 15
    rim_seated_max_px: int = 8   # 6 px at the one operator-confirmed seat: provisional

    # Static chamber feature for camera-motion checks.
    static_x: tuple[int, int] = (820, 960)
    static_y: tuple[int, int] = (950, 1150)
    # Horizontal dock profile for slot alignment against a taught template.
    align_x: tuple[int, int] = (800, 1650)
    align_y: tuple[int, int] = (770, 835)
    align_max_lag: int = 200
    align_min_score: float = 0.9


GEOMETRY = LLCamGeometry()


# --- frames ---------------------------------------------------------------------------


def prepare(image: Any, geometry: LLCamGeometry = GEOMETRY) -> np.ndarray:
    """JPEG bytes, a PIL image or an array -> deskewed grayscale float32 frame."""
    from PIL import Image  # noqa: PLC0415 - optional at import time

    if isinstance(image, (bytes, bytearray)):
        im = Image.open(io.BytesIO(image))
    elif isinstance(image, np.ndarray):
        arr = image
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)
        im = Image.fromarray(arr)
    else:
        im = image
    im = im.convert("L")
    if im.size != (geometry.frame_shape[1], geometry.frame_shape[0]):
        raise ValueError(f"cam-LL frame must be {geometry.frame_shape[::-1]}, got {im.size}")
    im = im.rotate(geometry.deskew_deg, resample=Image.BICUBIC, center=geometry.deskew_center)
    return np.asarray(im, dtype=np.float32)


def _band(img: np.ndarray, x: tuple[int, int], y: tuple[int, int], axis: int) -> np.ndarray:
    return img[y[0]:y[1], x[0]:x[1]].astype(np.float64).mean(axis=axis)


def _subpixel_peak(g: np.ndarray, i: int) -> float:
    if 0 < i < len(g) - 1:
        a, b, c = g[i - 1], g[i], g[i + 1]
        curv = a - 2 * b + c
        if curv < 0:
            return i + 0.5 * (a - c) / curv
    return float(i)


def _runs(mask: np.ndarray, start: int, min_len: int) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(mask):
        if mask[i]:
            j = i
            while j < len(mask) and mask[j]:
                j += 1
            if j - i >= min_len:
                out.append((start + i, j - i))
            i = j
        else:
            i += 1
    return out


# --- dock -----------------------------------------------------------------------------


@dataclass(frozen=True)
class DockEdge:
    y: float | None      # underside, px (None: no dock in the band)
    strength: float
    over_axis: bool | None  # dock above the grabber axis (None: can't tell)
    above_axis_level: float


def dock_edge(img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> DockEdge:
    prof = _band(img, g.dock_band_x, g.dock_search_y, axis=1)
    grad = np.gradient(prof)
    i = int(np.argmax(grad))
    strength = float(grad[i])
    y = g.dock_search_y[0] + _subpixel_peak(grad, i) if strength >= g.dock_min_strength else None
    level = float(_band(img, g.above_axis_x, g.above_axis_y, axis=1).mean())
    if level >= g.clear_above:
        over: bool | None = False
    elif level <= g.over_below:
        over = True
    else:
        over = None
    return DockEdge(y=y, strength=strength, over_axis=over, above_axis_level=level)


def static_profile(img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> np.ndarray:
    return np.diff(_band(img, g.static_x, g.static_y, axis=1))


@dataclass(frozen=True)
class CameraCheck:
    shift_px: float
    score: float
    ok: bool


def camera_check(reference_static: np.ndarray, img: np.ndarray,
                 g: LLCamGeometry = GEOMETRY, min_score: float = 0.9,
                 max_shift_px: float = 2.0) -> CameraCheck:
    """Has the camera (or its exposure) changed since the reference was taken?"""
    r = profile_shift(reference_static, static_profile(img, g), max_lag=15)
    ok = r.score >= min_score and not r.at_limit and abs(r.shift_px) <= max_shift_px
    return CameraCheck(shift_px=r.shift_px, score=r.score, ok=ok)


@dataclass(frozen=True)
class Deflection:
    up_px: float
    up_mm: float
    camera_shift_px: float
    valid: bool


def deflection(baseline_y: float, baseline_static: np.ndarray, img: np.ndarray,
               g: LLCamGeometry = GEOMETRY) -> Deflection:
    """Dock lift (+) or dip (-) since the baseline, corrected for camera motion.

    The baseline must be taken with the grabber **parked** at the same LL Z and LL rot:
    the underside height in the image depends on the dock rotation, and a baseline with
    the grabber already touching hides a ~0.12 mm lift (2026-12-17).
    """
    edge = dock_edge(img, g)
    cam = camera_check(baseline_static, img, g)
    if edge.y is None:
        return Deflection(float("nan"), float("nan"), cam.shift_px, False)
    # Not corrected by the static shift: the "static" region's shading changes as the
    # grabber moves, which added ~0.06 mm of scatter; the camera is rigidly mounted, so
    # the check only flags a moved camera or changed exposure.
    up_px = baseline_y - edge.y  # image y grows down
    return Deflection(up_px, up_px / g.v_px_per_mm, cam.shift_px, cam.ok)


# --- peg on the pin axis --------------------------------------------------------------


@dataclass(frozen=True)
class PegReading:
    """What the pin axis shows below the dock.

    ``flange_offset_px``: flange top minus dock underside (``rest_offset_px`` with the
    pin fully in the dock); ``pin_out_mm`` follows from it. ``rim_px`` is how much of
    the flange rim is visible (the open grabber hides it from below as it seats).
    ``released``: a long lit pin whose (unlit) tip has cleared the dock underside by
    ``tip_gap_mm``.
    """

    runs: tuple[tuple[int, int], ...]
    flange_top_y: float | None
    flange_offset_px: float | None
    pin_out_mm: float | None
    rim_px: int | None
    released: bool
    tip_gap_mm: float | None
    pin_attached_px: int


def peg(img: np.ndarray, dock_y: float, g: LLCamGeometry = GEOMETRY) -> PegReading:
    y0 = int(dock_y) + 3
    prof = _band(img, g.pin_band_x, (y0, g.bore_bottom_y), axis=1)
    runs = _runs(prof > g.lit, y0, min_len=3)
    attached = [r for r in runs if r[0] <= dock_y + g.attach_px]
    pin_attached = attached[0][1] if attached else 0
    detached = [r for r in runs if r[0] > dock_y + g.attach_px]

    released = False
    tip_gap = None
    if not attached and detached and detached[0][1] >= g.released_min_px:
        lit_gap = detached[0][0] - dock_y
        tip_gap = (lit_gap - g.tip_dome_px) / g.v_px_per_mm
        released = lit_gap >= g.tip_dome_px + g.released_margin_px

    flange = None
    if not released:
        rims = [r for r in detached if r[1] < g.rim_max_px]
        flange = rims[0] if rims else None
    if flange is None:
        return PegReading(tuple(runs), None, None, None, None, released, tip_gap,
                          pin_attached)
    offset = flange[0] - dock_y
    pin_out = max(0.0, (offset - g.rest_offset_px) / g.v_px_per_mm)
    return PegReading(tuple(runs), float(flange[0]), float(offset), pin_out, flange[1],
                      released, tip_gap, pin_attached)


# --- grabber --------------------------------------------------------------------------


@dataclass(frozen=True)
class ProngReading:
    x: float | None
    contrast: float
    state: str  # "open" | "closed" | "unknown" | "not_visible"
    top_y: int | None
    z_from_image: float | None  # from the prong top and the open/closed line


def prong(img: np.ndarray, grabber_z: float, dock_y: float | None,
          g: LLCamGeometry = GEOMETRY) -> ProngReading:
    """Left prong position: gripper state from its x, grabber height from its top."""
    # Sample rows well inside the prong: below the lower of the two predicted tops.
    top_pred = max(_prong_top_line(g.prong_top_open, grabber_z),
                   _prong_top_line(g.prong_top_closed, grabber_z))
    r0 = int(max(top_pred + 25, 900))
    r1 = int(min(top_pred + 75, g.bore_bottom_y - 10))
    if r1 - r0 < 10:
        return ProngReading(None, 0.0, "not_visible", None, None)
    xp = _band(img, g.prong_search_x, (r0, r1), axis=0)
    i = int(np.argmin(xp))
    med = float(np.median(xp))
    contrast = med - float(xp[i])
    if contrast < 15.0:
        return ProngReading(None, contrast, "not_visible", None, None)
    w = np.clip(med - xp, 0, None)
    w[:max(0, i - 8)] = 0
    w[i + 9:] = 0
    x = g.prong_search_x[0] + float((w * np.arange(len(xp))).sum() / w.sum())
    if x <= g.prong_open_max_x:
        state = "open"
    elif x >= g.prong_closed_min_x:
        state = "closed"
    else:
        state = "unknown"

    top = z_img = None
    if state in ("open", "closed"):
        line = g.prong_top_open if state == "open" else g.prong_top_closed
        expected = _prong_top_line(line, grabber_z)
        floor = (dock_y if dock_y is not None else 0.0) + g.prong_min_below_dock_px
        # Where the top should be inside the flange stack it can't be seen: skip it
        # rather than latch onto another dark edge.
        top = _prong_top(img, x, dock_y, g) if expected >= floor else None
        plausible = (
            top is not None
            and top >= floor
            and abs(top - expected) <= g.prong_top_window_px
        )
        if plausible:
            z_img = (line[0] - top) / line[1]
        else:
            top = None
    return ProngReading(x, contrast, state, top, z_img)


def _prong_top_line(line: tuple[float, float], z: float) -> float:
    intercept, slope = line
    return intercept - slope * z


def _prong_top(img: np.ndarray, x: float, dock_y: float | None,
               g: LLCamGeometry) -> int | None:
    """First dark row of the prong below a stretch of background, scanning down."""
    xb = int(round(x))
    start = int((dock_y if dock_y is not None else g.dock_search_y[0]) + 4)
    col = img[start:g.bore_bottom_y, xb - 2:xb + 3].astype(np.float64).mean(axis=1)
    bg = img[start:g.bore_bottom_y, xb - 25:xb - 15].astype(np.float64).mean(axis=1)
    bright = col >= 0.6 * np.maximum(bg, 1.0)
    dark = col < 0.4 * np.maximum(bg, 1.0)
    seen_bg = 0
    for k in range(len(col)):
        if bright[k]:
            seen_bg += 1
        elif dark[k] and seen_bg >= 4:
            return start + k
    return None


# --- slot alignment -------------------------------------------------------------------


def align_profile(img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> np.ndarray:
    return np.diff(_band(img, g.align_x, g.align_y, axis=0))


@dataclass(frozen=True)
class AlignReading:
    offset_px: float
    correction_mm: float  # LL Z move that cancels the offset
    score: float
    trusted: bool


def align(template: np.ndarray, img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> AlignReading:
    """Dock offset from a taught template (a frame with this hole on the grabber axis).

    Good to well under 0.01 mm near the template; beyond a few mm the dock leaves the
    view and the score drops, so ``trusted`` is False and the result must not be used.
    """
    r = profile_shift(template, align_profile(img, g), max_lag=g.align_max_lag)
    trusted = r.score >= g.align_min_score and not r.at_limit
    return AlignReading(r.shift_px, float(-r.shift_px / g.h_px_per_mm), r.score, trusted)
