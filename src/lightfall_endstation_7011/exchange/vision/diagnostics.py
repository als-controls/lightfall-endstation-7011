"""Before/after frame comparison for cam-LL: did the camera move, or did something else?

Built on 2026-12-21, when the camera was knocked ~10 px sideways while the load-lock
light was adjusted and the old shading-patch check blamed the light. Give it two frames
taken with **no motor moved in between** (or the same pose on different days). It
measures how far each feature moved, as lighting-robust gradient profiles:

- bore rim and strut (fixed chamber),
- the pin / grabber below the dock (moves only with grabber Z),
- dock holes, notches and the alignment band (move only with LL Z / ll_rot),
- the dock underside (vertical),
- the camera offset of each frame against the calibration patch.

If the fixed rim, the grabber and the dock all shift by the same amount, the camera
moved. If only the dock shifted, the dock moved. If nothing shifted but the readings
changed, it is the light.

It also writes one picture (``out``) with:

- vertical strips alternating before/after (sideways shifts break vertical edges),
- the same after shifting the "after" frame by the measured offset (edges join up),
- horizontal strips (vertical shifts break horizontal edges),
- a red/cyan overlay, before = red, after = cyan (fringes show the shift), raw and
  compensated,
- a table of the numbers.

CLI::

    python -m lightfall_endstation_7011.exchange.vision.diagnostics BEFORE.jpg AFTER.jpg \\
        [-o out.jpg] [--open]

Frames are the saved observation JPEGs under ``~/.lightfall/exchange/vision/frames``.
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any

import numpy as np

from lightfall_endstation_7011.exchange.vision import llcam

# Deskewed-frame boxes (x0, y0, x1, y1) and the axis each feature is matched along.
FEATURES: dict[str, tuple[tuple[int, int, int, int], str]] = {
    "bore rim / strut (fixed chamber)": ((700, 600, 900, 900), "x"),
    "pin / grabber below the dock": ((1000, 960, 1300, 1140), "x"),
    "dock holes (LL Z)": ((800, 640, 1650, 760), "x"),
    "dock notches (LL Z)": ((820, 788, 1520, 812), "x"),
    "alignment band (templates)": ((800, 770, 1650, 835), "x"),
    "dock underside (vertical)": ((880, 780, 1460, 900), "y"),
    "camera-check patch (old, vertical)": ((820, 950, 960, 1150), "y"),
}
CROP = (760, 560, 1660, 1180)  # what the strip panels show


def load(path: str | Path) -> np.ndarray:
    return llcam.prepare(Path(path).read_bytes())


def feature_shift(a: np.ndarray, b: np.ndarray, box: tuple[int, int, int, int],
                  axis: str, max_lag: int = 30) -> tuple[int, float]:
    """Integer shift of ``b`` vs ``a`` along ``axis`` from normalised gradient profiles
    of the box (log intensity, so a brighter or dimmer light does not move it)."""
    x0, y0, x1, y1 = box
    ax = 0 if axis == "x" else 1  # average over rows for x, over columns for y
    pa = np.log(np.clip(a[y0:y1, x0:x1], 0, None) + 8.0).mean(axis=ax)
    pb = np.log(np.clip(b[y0:y1, x0:x1], 0, None) + 8.0).mean(axis=ax)
    da, db = np.diff(pa), np.diff(pb)
    n = len(da)
    lag = min(max_lag, n // 4)
    best = (0, -2.0)
    u = da[lag:n - lag] - da[lag:n - lag].mean()
    for k in range(-lag, lag + 1):
        v = db[lag + k:n - lag + k]
        v = v - v.mean()
        den = float(np.linalg.norm(u) * np.linalg.norm(v))
        s = float(u @ v / den) if den > 0 else 0.0
        if s > best[1]:
            best = (k, s)
    return best


def compare(before: str | Path, after: str | Path) -> dict[str, Any]:
    """Shifts of every feature from ``before`` to ``after`` and each frame's camera
    offset against the calibration patch."""
    a, b = load(before), load(after)
    ref = llcam.load_camera_ref()
    out: dict[str, Any] = {"before": str(before), "after": str(after),
                           "mean_before": round(float(a.mean()), 1),
                           "mean_after": round(float(b.mean()), 1), "features": {}}
    for name, (box, axis) in FEATURES.items():
        k, s = feature_shift(a, b, box, axis)
        out["features"][name] = {"axis": axis, "shift_px": k, "score": round(s, 3)}
    if ref is not None:
        for tag, img in (("before", a), ("after", b)):
            o = llcam.camera_offset(ref, img)
            out[f"camera_offset_{tag}"] = {
                "dx": round(o.dx, 2), "dy": round(o.dy, 2), "score": round(o.score, 3),
                "reliable": o.reliable, "why": o.why,
                "lighting_ratio": None if o.lighting_ratio is None else round(o.lighting_ratio, 2)}
    return out


def _norm(img: np.ndarray, dx: int = 0, dy: int = 0) -> np.ndarray:
    x0, y0, x1, y1 = CROP
    c = np.roll(np.roll(img, dy, axis=0), dx, axis=1)[y0:y1, x0:x1].astype(np.float64)
    lo, hi = np.percentile(c, 1), np.percentile(c, 99.7)
    return np.clip((c - lo) / max(hi - lo, 1e-6) * 255, 0, 255)


def _strips(p: np.ndarray, q: np.ndarray, w: int, axis: int) -> np.ndarray:
    o = p.copy()
    n = p.shape[1 - axis] if axis == 0 else p.shape[0]
    for i in range(0, n, 2 * w):
        if axis == 0:  # vertical strips
            o[:, i + w:i + 2 * w] = q[:, i + w:i + 2 * w]
        else:
            o[i + w:i + 2 * w, :] = q[i + w:i + 2 * w, :]
    return o


def picture(before: str | Path, after: str | Path, out: str | Path,
            result: dict[str, Any] | None = None) -> Path:
    """Write the strip / red-cyan comparison picture; returns its path."""
    from PIL import Image, ImageDraw, ImageFont  # noqa: PLC0415

    result = result or compare(before, after)
    a, b = load(before), load(after)
    # compensate by the camera's own shift: the fixed rim feature (x) and the underside (y)
    feats = result["features"]
    dx = -feats["bore rim / strut (fixed chamber)"]["shift_px"]
    dy = -feats["dock underside (vertical)"]["shift_px"]
    A, B, Bc = _norm(a), _norm(b), _norm(b, dx, dy)
    red_cyan = lambda p, q: np.dstack([p, q, q]).astype(np.uint8)  # noqa: E731
    panels = [
        ("vertical strips: before | after", _strips(A, B, 36, 0)),
        (f"vertical strips, after shifted ({dx:+d}, {dy:+d}) px", _strips(A, Bc, 36, 0)),
        ("horizontal strips: before | after", _strips(A, B, 30, 1)),
        ("red/cyan: before = red, after = cyan", red_cyan(A, B)),
        (f"red/cyan, after shifted ({dx:+d}, {dy:+d}) px", red_cyan(A, Bc)),
    ]
    H, W = A.shape
    cols, rows, head = 3, 2, 40
    canvas = Image.new("RGB", (cols * W, rows * (H + head)), (30, 30, 30))
    draw = ImageDraw.Draw(canvas)
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 24)
    except OSError:
        font = ImageFont.load_default()
    for i, (title, arr) in enumerate(panels):
        cx, cy = (i % cols) * W, (i // cols) * (H + head)
        canvas.paste(Image.fromarray(arr.astype(np.uint8)).convert("RGB"), (cx, cy + head))
        draw.text((cx + 8, cy + 6), title, fill=(255, 255, 0), font=font)
    lines = [f"before {Path(before).name[:34]}", f"after  {Path(after).name[:34]}",
             f"mean light {result['mean_before']} -> {result['mean_after']}",
             "feature shifts after - before (px):"]
    for name, f in feats.items():
        lines.append(f"  {name[:34]:34s} {f['axis']} {f['shift_px']:+3d}  ({f['score']:.2f})")
    for tag in ("before", "after"):
        o = result.get(f"camera_offset_{tag}")
        if o:
            lines.append(f"camera offset {tag}: ({o['dx']:+.1f}, {o['dy']:+.1f}) "
                         + ("ok" if o["reliable"] else "unreliable"))
    cx, cy = 2 * W, H + head
    for j, s in enumerate(lines):
        draw.text((cx + 12, cy + 50 + j * 30), s, fill=(230, 230, 230), font=font)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, quality=90)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("-o", "--out", default="/tmp/llcam_compare.jpg")
    ap.add_argument("--open", action="store_true", help="open the picture (xdg-open)")
    args = ap.parse_args(argv)
    result = compare(args.before, args.after)
    path = picture(args.before, args.after, args.out, result)
    result["picture"] = str(path)
    print(json.dumps(result, indent=1))
    if args.open:
        subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
