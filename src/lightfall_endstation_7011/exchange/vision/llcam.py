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

Coordinates are full-frame pixels after deskewing (rotate 4.25° about (1150, 900);
:func:`to_raw` maps them back onto the camera image). Vertical scale 14.5 px/mm (prong
top vs grabber readback, 0.09 mm rms); horizontal -19.96 px/mm for LL Z (dock moves to
+x when LL Z decreases).

Camera pose (2026-12-18). Every window above assumes the camera's roll, zoom and
position of 2026-12-17; :func:`camera_pose` measures the two that a bumped or re-aimed
camera changes most and that the fixed windows cannot absorb:

- **zoom**: the period of the three notches in the dock's lower face, which sit at the
  hole pitch (12.60 mm). 250.1-250.6 px on every frame of 2026-12-17/18 (±0.1 %); it
  does not change as the dock slides along LL Z, so it is a scale at the dock plane.
- **roll**: the slope of the dock's long underside line (≈450 px, 0.15-0.35 px rms).
  It also depends on the dock pose (≈0.1° over 3° of ll_rot, more under load), so it
  is compared with the slope stored at the same pose (baseline, reference) with the
  grabber parked: the same pose repeated to 0.0004°; a synthetic roll of ±0.05-0.2° is
  read back to ±0.015°.

Horizontal camera shift has no fixed feature yet (the bore rim is too faint); it shows
only indirectly, e.g. as an open prong outside its usual x.
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from pathlib import Path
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

    # Camera pose (2026-12-18). Dock underside line for roll: dark dock above, lit
    # background below; columns clear of the end tabs and the right-hand wedge.
    edge_line_x: tuple[int, int] = (880, 1460)
    edge_line_y: tuple[int, int] = (815, 875)
    edge_line_step: int = 4
    edge_line_min_strength: float = 6.0
    edge_line_min_points: int = 30
    edge_line_max_rms_px: float = 0.6
    # Notches in the dock's lower face, one per hole pitch, for zoom.
    notch_y: tuple[int, int] = (788, 812)
    notch_x: tuple[int, int] = (820, 1520)
    notch_lag: tuple[int, int] = (200, 300)
    notch_min_score: float = 0.45
    notch_period_ref_px: float = 250.5   # mean of 2026-12-17/18 frames (250.1-250.6)
    hole_pitch_mm: float = 12.60
    max_zoom_change: float = 0.003       # 0.3 % (0.75 px of the notch period)
    # The notch period also depends on ll_rot: the lower face turns relative to the line of
    # sight, so the notches look closer together away from the pass angle. Fit on 156 frames
    # of 2026-12-17/18/21 (before the 2026-12-21 knock), ll_rot -272.7 .. -265.0: +0.0999
    # px/deg about -268.06 (250.52 px there), 0.17 px rms either side of the line. So
    # zoom = period / (ref * (1 + k * (ll_rot - pivot))). Beyond zoom_angle_range_deg
    # of the pivot it is extrapolated (flagged).
    zoom_angle_coeff_per_deg: float = 0.0999 / 250.52
    zoom_angle_pivot_deg: float = -268.06
    zoom_angle_range_deg: tuple[float, float] = (-5.0, 3.5)
    # With a zoom reference re-taught after a camera change, the run-time check compares
    # against that reference (max_zoom_change); this looser limit vs the 2026-12-17
    # calibration still says when the fixed windows may no longer fit.
    max_zoom_vs_calibration: float = 0.01
    max_roll_change_deg: float = 0.05    # ≈0.4 px across the dock band

    # Camera offset (2026-12-21): the lower-left bore rim and the fixed strut left of
    # the dock, matched as log-intensity gradients against the calibration frame
    # (camera_ref_20261218.png). Clear of the dock at every LL Z (its left end reaches
    # x ≈ 650 at LL Z 140, but only above y ≈ 860) and of the grabber collar (x ≥ 1005).
    # On 237 frames of 2026-12-17/18 it read (0, 0) ±0.3 px at every LL Z, ll_rot and
    # grabber height; the camera knocked on 2026-12-21 read (-10.4, +0.5).
    cam_ref_box: tuple[int, int, int, int] = (690, 880, 990, 1150)  # x0, y0, x1, y1
    cam_ref_split_x: int = 840            # the two halves must agree (occlusion, glare)
    cam_ref_max_lag: int = 30
    cam_ref_min_score: float = 0.65       # 0.78-0.84 in good light, 0.60-0.63 dim, 0.72 relit
    cam_ref_max_split_px: float = 1.5
    cam_max_compensation_px: float = 25.0  # beyond this the windows can't be trusted
    cam_max_jump_px: float = 3.0           # between consecutive reliable offsets
    cam_register_min_px: float = 0.75      # below: noise (≤0.6 px on 12-17/18), no shift
    # The applied offset only follows a reliable measurement that differs from it by more
    # than this; frame-to-frame noise (up to ~1 px on 12-18) would otherwise jitter the
    # registered frame and with it the dock edge (0.4 px ≈ 0.03 mm of deflection).
    cam_hold_px: float = 1.0
    # Light on the rim region relative to the calibration frame (12-21 morning: ≈0.2).
    lighting_min_ratio: float = 0.5
    lighting_max_ratio: float = 2.5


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


def to_raw(x: float, y: float, g: LLCamGeometry | None = None) -> tuple[float, float]:
    """Deskewed frame coordinates -> raw camera image coordinates (the inverse of
    :func:`prepare`'s rotation; checked to 0.05 px on synthetic dots)."""
    g = g or GEOMETRY
    th = np.radians(g.deskew_deg)
    cx, cy = g.deskew_center
    dx, dy = x - cx, y - cy
    return (cx + np.cos(th) * dx - np.sin(th) * dy,
            cy + np.sin(th) * dx + np.cos(th) * dy)


def to_deskewed(x: float, y: float, g: LLCamGeometry | None = None) -> tuple[float, float]:
    """Raw camera image coordinates -> deskewed frame coordinates."""
    g = g or GEOMETRY
    th = np.radians(g.deskew_deg)
    cx, cy = g.deskew_center
    dx, dy = x - cx, y - cy
    return (cx + np.cos(th) * dx + np.sin(th) * dy,
            cy - np.sin(th) * dx + np.cos(th) * dy)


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


# --- camera offset and registration -----------------------------------------------------
#
# The camera can be knocked (2026-12-21: 10 px sideways while the light was adjusted).
# Instead of re-teaching every window, template and reference, measure the camera's
# translation against the calibration frame on a fixed chamber feature and shift each
# frame back (register it) before measuring. The match uses log-intensity gradients, so
# a brighter or dimmer light (a multiplicative change) does not move it; a moved light
# spot still can, which the two-halves agreement check catches.

_CAM_REF_FILE = Path(__file__).parent / "data" / "camera_ref_20261218.png"


def camera_ref_patch(img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> np.ndarray:
    """The reference region (with a 1 px border for the gradients) of a deskewed frame."""
    x0, y0, x1, y1 = g.cam_ref_box
    return np.asarray(img[y0 - 1:y1 + 1, x0 - 1:x1 + 1], np.float32).copy()


def load_camera_ref(path: Path | None = None) -> np.ndarray | None:
    """The calibration patch shipped with the package (2026-12-18 17:19, hole 2, parked,
    the pose every window was calibrated in), or ``path`` if given."""
    from PIL import Image  # noqa: PLC0415

    p = Path(path) if path is not None else _CAM_REF_FILE
    if not p.exists():
        return None
    return np.asarray(Image.open(p), np.float32)


def _log_grads(patch: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    lg = np.log(np.clip(patch.astype(np.float64), 0.0, None) + 8.0)
    return (lg[1:-1, 2:] - lg[1:-1, :-2]) / 2.0, (lg[2:, 1:-1] - lg[:-2, 1:-1]) / 2.0


def _match(ref_gx: np.ndarray, ref_gy: np.ndarray, cur_gx: np.ndarray,
           cur_gy: np.ndarray, lag: int) -> tuple[float, float, float, bool]:
    """Normalised cross-correlation of two gradient fields over ±lag px.
    Returns (dx, dy, score, at_limit): where the reference content sits in ``cur``."""
    from scipy.signal import correlate  # noqa: PLC0415

    rx, ry = ref_gx - ref_gx.mean(), ref_gy - ref_gy.mean()
    rnorm = float(np.sqrt((rx ** 2).sum() + (ry ** 2).sum()))
    if rnorm <= 0:
        return 0.0, 0.0, 0.0, True
    ones = np.ones_like(rx)
    n = rx.size
    num = correlate(cur_gx, rx, mode="valid", method="fft") \
        + correlate(cur_gy, ry, mode="valid", method="fft")
    mx = correlate(cur_gx, ones, mode="valid", method="fft") / n
    my = correlate(cur_gy, ones, mode="valid", method="fft") / n
    energy = (correlate(cur_gx ** 2, ones, mode="valid", method="fft")
              + correlate(cur_gy ** 2, ones, mode="valid", method="fft")
              - n * (mx ** 2 + my ** 2))
    score = num / (np.sqrt(np.clip(energy, 1e-12, None)) * rnorm)
    i, j = np.unravel_index(int(np.argmax(score)), score.shape)
    at_limit = i in (0, score.shape[0] - 1) or j in (0, score.shape[1] - 1)
    dy = i + (_subpixel_peak(score[:, j], i) - i)
    dx = j + (_subpixel_peak(score[i, :], j) - j)
    return float(dx - lag), float(dy - lag), float(score[i, j]), bool(at_limit)


@dataclass(frozen=True)
class CameraOffset:
    """Camera translation vs the calibration frame, in deskewed px (+x right, +y down):
    a feature at (x, y) in the calibration frame is at (x + dx, y + dy) in this one."""

    dx: float
    dy: float
    score: float
    reliable: bool
    parts: tuple[tuple[float, float, float], ...]  # (dx, dy, score) per half
    lighting_ratio: float | None
    why: str = ""

    @property
    def magnitude(self) -> float:
        return float(np.hypot(self.dx, self.dy))


def camera_offset(ref_patch: np.ndarray, img: np.ndarray,
                  g: LLCamGeometry = GEOMETRY) -> CameraOffset:
    """Measure the camera offset on the fixed rim region (see the geometry notes)."""
    x0, y0, x1, y1 = g.cam_ref_box
    lag = g.cam_ref_max_lag
    H, W = img.shape[:2]
    if x0 - lag - 1 < 0 or y0 - lag - 1 < 0 or x1 + lag + 1 > W or y1 + lag + 1 > H:
        return CameraOffset(0.0, 0.0, 0.0, False, (), None, "reference region off the frame")
    cur = np.asarray(img[y0 - lag - 1:y1 + lag + 1, x0 - lag - 1:x1 + lag + 1], np.float64)
    ref_mean = float(ref_patch.mean())
    lighting = float(cur[lag:-lag, lag:-lag].mean()) / ref_mean if ref_mean > 0 else None
    rgx, rgy = _log_grads(ref_patch)
    cgx, cgy = _log_grads(cur)
    dx, dy, score, at_limit = _match(rgx, rgy, cgx, cgy, lag)
    parts = []
    s = g.cam_ref_split_x - x0  # split column inside the patch gradients
    for a, b in ((0, s), (s, rgx.shape[1])):
        pdx, pdy, psc, _ = _match(rgx[:, a:b], rgy[:, a:b],
                                  cgx[:, a:b + 2 * lag], cgy[:, a:b + 2 * lag], lag)
        parts.append((pdx, pdy, psc))
    why = ""
    if lighting is not None and lighting < g.lighting_min_ratio:
        why = (f"too dark to measure (light {lighting:.2f}x the calibration frame; on "
               "2026-12-21 a dim rim read a false -2 px)")
    elif at_limit:
        why = f"offset at the ±{lag} px search limit"
    elif score < g.cam_ref_min_score:
        why = f"weak match (score {score:.2f} < {g.cam_ref_min_score})"
    elif any(abs(p[0] - dx) > g.cam_ref_max_split_px or abs(p[1] - dy) > g.cam_ref_max_split_px
             for p in parts):
        why = ("the two halves of the rim region disagree "
               + ", ".join(f"({p[0]:+.1f}, {p[1]:+.1f})" for p in parts)
               + ": occlusion, glare or a moved light")
    return CameraOffset(dx, dy, score, not why, tuple(parts), lighting, why)


def register(img: np.ndarray, dx: float, dy: float,
             g: LLCamGeometry = GEOMETRY) -> np.ndarray:
    """Shift a frame by (-dx, -dy) so its features sit where the calibration frame had
    them; the windows, templates and references then apply unchanged. Offsets within
    the measurement noise (``cam_register_min_px``) leave the frame untouched rather
    than blur it by interpolation."""
    if float(np.hypot(dx, dy)) < g.cam_register_min_px:
        return img
    from scipy.ndimage import shift  # noqa: PLC0415

    return shift(np.asarray(img, np.float32), (-dy, -dx), order=1, mode="nearest")


# --- camera pose ----------------------------------------------------------------------


@dataclass(frozen=True)
class EdgeLine:
    """Straight-line fit to the dock underside: y = y_at(x) in the deskewed frame."""

    slope_deg: float | None
    y_axis: float | None      # line height at the grabber axis (x = deskew centre)
    rms_px: float | None
    n: int
    x_span: tuple[float, float] | None
    points: tuple[tuple[float, float], ...] = ()  # kept points, for overlays

    @property
    def valid(self) -> bool:
        return self.slope_deg is not None


def dock_edge_line(img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> EdgeLine:
    xs: list[float] = []
    ys: list[float] = []
    y0, y1 = g.edge_line_y
    for x in range(g.edge_line_x[0], g.edge_line_x[1], g.edge_line_step):
        prof = img[y0:y1, x:x + g.edge_line_step].astype(np.float64).mean(axis=1)
        grad = np.gradient(prof)
        i = int(np.argmax(grad))
        if grad[i] >= g.edge_line_min_strength and 0 < i < len(grad) - 1:
            xs.append(x + g.edge_line_step / 2)
            ys.append(y0 + _subpixel_peak(grad, i))
    if len(xs) < g.edge_line_min_points:
        return EdgeLine(None, None, None, len(xs), None)
    X, Y = np.asarray(xs), np.asarray(ys)
    keep = np.abs(Y - np.median(Y)) < 3.0  # the underside, not the tabs above it
    p = np.zeros(2)
    for _ in range(6):
        if keep.sum() < g.edge_line_min_points:
            return EdgeLine(None, None, None, int(keep.sum()), None)
        p = np.polyfit(X[keep], Y[keep], 1)
        r = Y - np.polyval(p, X)
        mad = 1.4826 * float(np.median(np.abs(r[keep])))
        keep = np.abs(r) < max(3 * mad, 0.4)
    r = Y - np.polyval(p, X)
    rms = float(np.std(r[keep]))
    n = int(keep.sum())
    if n < g.edge_line_min_points or rms > g.edge_line_max_rms_px:
        return EdgeLine(None, None, rms, n, None)
    return EdgeLine(float(np.degrees(np.arctan(p[0]))),
                    float(np.polyval(p, g.deskew_center[0])), rms, n,
                    (float(X[keep].min()), float(X[keep].max())),
                    tuple(zip(X[keep].tolist(), Y[keep].tolist())))


@dataclass(frozen=True)
class NotchPeriod:
    period_px: float | None
    score: float

    @property
    def valid(self) -> bool:
        return self.period_px is not None


def notch_period(img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> NotchPeriod:
    """Spacing of the dock's lower-face notches (one per hole pitch), by
    autocorrelation of the horizontal gradient profile."""
    prof = _band(img, g.notch_x, g.notch_y, axis=0)
    grad = np.gradient(prof)
    grad = grad - grad.mean()
    lags = np.arange(g.notch_lag[0], g.notch_lag[1])
    corr = np.empty(len(lags))
    for k, lag in enumerate(lags):
        a, b = grad[:-lag], grad[lag:]
        den = np.sqrt(np.dot(a, a) * np.dot(b, b))
        corr[k] = np.dot(a, b) / den if den > 0 else 0.0
    i = int(np.argmax(corr))
    score = float(corr[i])
    if score < g.notch_min_score or i in (0, len(corr) - 1):
        return NotchPeriod(None, score)
    return NotchPeriod(float(lags[0] + _subpixel_peak(corr, i)), score)


@dataclass(frozen=True)
class CameraPose:
    """What the frame says about the camera's roll and zoom (see the module notes)."""

    edge: EdgeLine
    notch: NotchPeriod
    zoom: float | None          # notch period / reference (1.0 = 2026-12-17 calibration)
    px_per_mm_dock: float | None

    @property
    def zoom_ok(self) -> bool | None:
        if self.zoom is None:
            return None
        return abs(self.zoom - 1.0) <= GEOMETRY.max_zoom_change


def zoom_angle_factor(ll_rot: float | None,
                      g: LLCamGeometry = GEOMETRY) -> tuple[float, float | None, bool]:
    """``(factor, delta_deg, extrapolated)``: how much the notch period at ``ll_rot`` is
    expected to differ from the one at the pivot angle (face A pass angle) with the
    camera unchanged. ``factor`` 1.0 and ``delta_deg`` None when ll_rot is unknown or not
    near face A (the notches are only measured there)."""
    if ll_rot is None:
        return 1.0, None, False
    d = (ll_rot - g.zoom_angle_pivot_deg + 180.0) % 360.0 - 180.0
    if abs(d) > 20.0:
        return 1.0, None, False
    lo, hi = g.zoom_angle_range_deg
    return 1.0 + g.zoom_angle_coeff_per_deg * d, d, not (lo <= d <= hi)


def camera_pose(img: np.ndarray, g: LLCamGeometry = GEOMETRY) -> CameraPose:
    edge = dock_edge_line(img, g)
    notch = notch_period(img, g)
    zoom = None if notch.period_px is None else notch.period_px / g.notch_period_ref_px
    ppm = None if notch.period_px is None else notch.period_px / g.hole_pitch_mm
    return CameraPose(edge, notch, zoom, ppm)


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
