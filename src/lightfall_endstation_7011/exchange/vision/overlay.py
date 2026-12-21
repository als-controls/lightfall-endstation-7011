"""What to draw over the live Load Lock Cam: the measurement windows and what was found.

:func:`build_overlay` takes a **raw** camera frame (as shown in the Sample Transfer
panel), runs the same measurements the exchange tools use
(:func:`lightfall_endstation_7011.exchange.vision_service.analyse`) and returns shapes
in raw image coordinates (x = column, y = row), plus text lines. No Qt here: the panel
draws the shapes, the tests check them.

Shown:

- the fixed windows every reading is taken in (dock band, above-axis patch, pin band,
  prong window, static chamber patch, alignment band, underside-line and notch bands);
- the dock underside: the point in the dock band and the fitted line (roll);
- the notch period (zoom) and the prong position (gripper state);
- the baseline / rotation-reference edge heights of this pose, when the positions are
  known, so the live edge can be compared with them by eye;
- a horizon: where the underside line would lie at the slope stored with the baseline
  (a rolled camera shows as the two lines diverging).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from lightfall_endstation_7011.exchange.interlocks import MachineState
from lightfall_endstation_7011.exchange.vision import llcam

# Colours (Qt names or #rrggbb), by role.
WINDOW = "#7f8c8d"
DOCK = "#00e5ff"
LINE = "#ff4fd8"
REF = "#7CFC00"
BASE = "#ffd166"
PRONG = "#ff9f1c"
PIN = "#f1fa8c"
WARN = "#ff3b30"


@dataclass(frozen=True)
class Shape:
    kind: str                      # "poly" (closed), "line" (open polyline), "point", "text"
    points: tuple[tuple[float, float], ...]
    color: str
    label: str = ""
    dashed: bool = False
    width: float = 1.5


@dataclass
class Overlay:
    shapes: list[Shape] = field(default_factory=list)
    text: list[str] = field(default_factory=list)
    observation: dict[str, Any] = field(default_factory=dict)
    ok: bool | None = None       # camera pose check (None: could not be measured)


def _rect(x: tuple[float, float], y: tuple[float, float], color: str, label: str,
          g: llcam.LLCamGeometry, dashed: bool = True) -> Shape:
    corners = [(x[0], y[0]), (x[1], y[0]), (x[1], y[1]), (x[0], y[1])]
    return Shape("poly", tuple(llcam.to_raw(cx, cy, g) for cx, cy in corners), color,
                 label, dashed=dashed, width=1.0)


def _hline(y: float, x: tuple[float, float], color: str, label: str,
           g: llcam.LLCamGeometry, dashed: bool = False, slope_deg: float = 0.0,
           width: float = 1.5) -> Shape:
    """A line through (axis x, y) at ``slope_deg`` in the deskewed frame."""
    cx = g.deskew_center[0]
    k = np.tan(np.radians(slope_deg))
    pts = [(xx, y + k * (xx - cx)) for xx in x]
    return Shape("line", tuple(llcam.to_raw(px, py, g) for px, py in pts), color, label,
                 dashed=dashed, width=width)


def window_shapes(g: llcam.LLCamGeometry = llcam.GEOMETRY) -> list[Shape]:
    """The fixed measurement windows (deskewed rectangles drawn on the raw image)."""
    return [
        _rect(g.dock_band_x, g.dock_search_y, WINDOW, "dock band", g),
        _rect(g.above_axis_x, g.above_axis_y, WINDOW, "above axis", g),
        _rect(g.pin_band_x, (g.dock_search_y[0], g.bore_bottom_y), PIN, "pin axis", g),
        _rect(g.prong_search_x, (900, g.bore_bottom_y), PRONG, "prong", g),
        _rect(g.static_x, g.static_y, WINDOW, "static (camera check)", g),
        _rect(g.align_x, g.align_y, WINDOW, "alignment band", g),
        _rect(g.edge_line_x, g.edge_line_y, LINE, "underside line (roll)", g),
        _rect(g.notch_x, g.notch_y, LINE, "notches (zoom)", g),
    ]


def state_from(positions: dict[str, float | None]) -> MachineState:
    """A MachineState for :func:`analyse` from axis readbacks (flags unknown)."""
    z = positions.get("grabber_z")
    return MachineState(positions=dict(positions),
                        flags={"grabber_parked": None if z is None else z <= 4.5})


def build_overlay(raw: np.ndarray, positions: dict[str, float | None] | None = None,
                  store: Any = None, g: llcam.LLCamGeometry = llcam.GEOMETRY,
                  parked_mm: float = 4.5, show_windows: bool = True) -> Overlay:
    """Shapes and text for one raw frame (RGB or grayscale, the camera's full size)."""
    from lightfall_endstation_7011.exchange.vision_service import (
        VisionStore,
        analyse,
        camera_offset_reading,
    )

    img = llcam.prepare(raw, g)
    positions = positions or {}
    store = store if store is not None else VisionStore(path=None)  # type: ignore[arg-type]
    state = state_from(positions)
    # Measure on the registered frame (calibration pose), draw shifted back onto the
    # live image so the windows sit where they actually look.
    offset, (odx, ody) = camera_offset_reading(img, _camera_ref(), store, g)
    img = llcam.register(img, odx, ody, g)
    obs = analyse(img, state, store, g, None, parked_mm=parked_mm, offset=offset)
    out = Overlay(observation=obs)
    if show_windows:
        out.shapes.extend(window_shapes(g))

    dock = obs.get("dock", {})
    cam = obs.get("camera", {})
    out.ok = cam.get("ok")
    span = (g.edge_line_x[0], g.edge_line_x[1])

    # Underside line (roll) and the dock-band edge point.
    line = llcam.dock_edge_line(img, g)
    if line.valid:
        out.shapes.append(_hline(line.y_axis, line.x_span, LINE,
                                 f"underside {line.slope_deg:+.3f}°", g,
                                 slope_deg=line.slope_deg, width=2.0))
    if dock.get("edge_y") is not None:
        x = (g.dock_band_x[0] + g.dock_band_x[1]) / 2
        out.shapes.append(Shape("point", (llcam.to_raw(x, dock["edge_y"], g),), DOCK,
                                f"edge {dock['edge_y']:.1f}"))

    # References at this pose: baseline edge (and its stored slope), rotation reference.
    base = store.baseline_for(positions) if positions else None
    if base is not None:
        slope = base.edge_slope_deg if base.edge_slope_deg is not None else 0.0
        out.shapes.append(_hline(base.dock_y, span, BASE, "baseline", g, dashed=True,
                                 slope_deg=slope))
    rot = obs.get("rotation")
    if rot and not rot.get("ref_ll_z_mismatch"):
        out.shapes.append(_hline(rot["ref_dock_y"], span, REF, f"ref {rot['face']}", g,
                                 dashed=True))

    # Prong (gripper state).
    grip = obs.get("gripper", {})
    if grip.get("prong_x") is not None:
        px = grip["prong_x"]
        out.shapes.append(Shape("line", (llcam.to_raw(px, 900, g),
                                         llcam.to_raw(px, g.bore_bottom_y, g)),
                                PRONG, f"prong {grip['state']}", width=2.0))

    # Text block.
    t = out.text
    if cam.get("zoom") is not None:
        ref = "ref" if cam.get("zoom_ref") == "taught" else "cal"
        t.append(f"zoom {100 * (cam['zoom'] - 1):+.2f} % vs {ref} (notch "
                 f"{cam['notch_period_px']:.1f} px, {cam['px_per_mm_dock']:.2f} px/mm)")
    else:
        t.append("zoom: notches not in view")
    if "roll_change_deg" in cam:
        t.append(f"roll {cam['roll_change_deg']:+.3f}° vs baseline")
    elif cam.get("edge_slope_deg") is not None:
        why = ("grabber not parked" if positions.get("grabber_z") is not None
               and positions["grabber_z"] > parked_mm
               else "baseline taught before slopes were stored" if base is not None
               else "no parked baseline at this pose")
        t.append(f"underside slope {cam['edge_slope_deg']:+.3f}° (no roll check: {why})")
    if cam.get("ok") is False:
        t.append("CAMERA POSE CHANGED: " + "; ".join(cam.get("problems", [])))
    if "deflection_mm" in dock:
        t.append(f"deflection {dock['deflection_mm']:+.3f} mm")
    if rot:
        t.append(f"rotation {rot['dy_px']:+.2f} px vs {rot['face']}"
                 + (" (other LL Z)" if rot.get("ref_ll_z_mismatch") else ""))
    if grip.get("state"):
        t.append(f"gripper {grip['state']}")
    peg = obs.get("peg", {})
    if peg.get("released"):
        t.append(f"pin clear by {peg['tip_gap_mm']:.2f} mm")
    elif peg.get("seated"):
        t.append("seated")
    for key, a in (obs.get("align") or {}).items():
        if a.get("trusted"):
            t.append(f"{key} {a['correction_mm']:+.3f} mm")
    off = cam.get("offset") or {}
    if off:
        t.append(f"camera offset ({off.get('dx', 0):+.1f}, {off.get('dy', 0):+.1f}) px, "
                 + (f"{off['source']} (score {off['score']:.2f})"
                    if off.get("source") in ("measured", "held")
                    else f"{off.get('source', 'none').replace('_', ' ')}: {off.get('why', '')}"))
        if off.get("lighting_ratio") is not None:
            t.append(f"lighting {off['lighting_ratio']:.2f}x calibration")
    if float(np.hypot(odx, ody)) >= g.cam_register_min_px:
        th = np.radians(g.deskew_deg)
        rx = float(np.cos(th) * odx - np.sin(th) * ody)
        ry = float(np.sin(th) * odx + np.cos(th) * ody)
        out.shapes = [replace(sh, points=tuple((x + rx, y + ry) for x, y in sh.points))
                      for sh in out.shapes]
    return out


_REF_CACHE: list[np.ndarray | None] = []


def _camera_ref() -> np.ndarray | None:
    if not _REF_CACHE:
        _REF_CACHE.append(llcam.load_camera_ref())
    return _REF_CACHE[0]
