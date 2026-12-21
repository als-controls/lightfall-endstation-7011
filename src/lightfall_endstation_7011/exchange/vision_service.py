"""Camera guidance for the exchange: observe, remember baselines, and guard queues.

:class:`VisionService` grabs a cam-LL frame, runs every :mod:`.vision.llcam`
measurement that applies to the current machine state, and returns one
**observation**. Each observation is saved (frame + JSON) under ``data_dir``, so every
run grows the labelled dataset the measurements are calibrated on; the commissioning
session also stores it in the journal next to the operator's verdict (shadow mode).

Two things are taught and kept on disk:

- the **dock baseline**: dock underside height with the grabber parked, for one
  (LL Z, LL rot) pose. Deflection is only reported against a baseline of the current
  pose, because the underside height in the image depends on the dock rotation;
- **alignment templates**: the dock's horizontal profile with a given hole on the
  grabber axis, keyed e.g. ``face_a.hole1``. The best moment to teach one is while that
  hole's pin is engaged on the grabber (it is aligned by definition);
- **rotation references**: the dock underside height with the grabber parked at the
  ll_rot that is known to work, per face and hole (keyed ``face_a`` / ``face_a.hole2``;
  the reading uses the reference taught nearest the current LL Z). The edge moves with
  rotation, so its height against the reference is a rotation reading that does not
  depend on the ll_rot readback (which may be offset). The edge is not parallel to the
  LL Z travel (face A reads ~1.15 px higher at hole 2 than at hole 1 at the same angle),
  so a reference only applies near the LL Z it was taught at.

:func:`check_guard` turns an observation into a reason to stop a queue.

**Camera offset** (2026-12-21): every frame is first matched against the calibration
frame on a fixed part of the chamber (:func:`.llcam.camera_offset`) and shifted back
(:func:`.llcam.register`) before anything is measured, so a knocked camera does not
invalidate the windows, baselines, templates and references taught in the calibration
pose. Teaching registers the same way, so new references stay in that pose. When the
match is unreliable (dim light, glare, occlusion) the last reliable offset is used and
the observation says so; a reliable offset that jumps between frames, or one too large
to compensate, is a camera problem (the guards stop on it).
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from lightfall_endstation_7011.exchange.config import FACE_EXCHANGE_ANGLES
from lightfall_endstation_7011.exchange.interlocks import MachineState
from lightfall_endstation_7011.exchange.vision import llcam


class FrameSource(Protocol):
    def grab_jpeg(self) -> bytes: ...


# Pose tolerance for using a baseline or template taught at another pose.
POSE_TOL = {"ll_z": 0.05, "ll_rot": 0.05}
# Hole templates measure the dock's horizontal position, which rotation hardly changes
# (score 0.97 at 2 deg off vs 0.99 on): use them within this of the template's ll_rot
# readback, so they still work after an ll_rot offset change (report the difference).
TEMPLATE_ROT_TOL = 5.0

# Dock edge height vs rotation, relative to the known-good angle, for the rotation
# estimate: (ll_rot - good, edge_y - edge_y at the good angle) in (deg, px). Keyed by face
# (the part of a reference key before the first "."). Face A: mean of the five parked
# sweeps of 2026-12-17/18 (four at hole 1, one at hole 2; every point approached from the
# negative side after an overtravel), each taken relative to its own reading at the pass
# angle (readback -268.487, where the grabber passed both holes' flanges). Spread between
# sweeps: 0.01 px within ±0.3 deg, 0.07-0.47 px further out (backlash/settling at the
# -269.2..-269.7 points). Slope ~2.2 px/deg near the good angle. Re-derive after more
# sweeps; unknown beyond -2.2/+0.8 deg.
ROTATION_CURVES: dict[str, list[tuple[float, float]]] = {
    "face_a": [(-2.215, 3.53), (-1.717, 2.90), (-1.212, 2.00), (-0.714, 1.33),
               (-0.216, 0.47), (0.0, 0.0), (0.288, -0.62), (0.786, -1.73)],
    # Face B at hole 4 (2026-12-18): mean of two parked sweeps (grabber empty, then holding
    # the peg after a round trip to the clear position; they agree to +0.1..+0.7 px),
    # relative to the pass angle -178.061 and the face_b.hole4 reference (852.88 px).
    # Linear, about -1.9 px/deg, with no feature at the pass angle: it measures rotation
    # relative to the reference, it cannot find the pass angle by itself.
    "face_b": [(-2.443, 4.42), (-1.939, 3.44), (-1.441, 2.71), (-0.943, 1.68),
               (-0.438, 0.69), (0.0, 0.0), (0.060, -0.16), (0.558, -1.02), (1.062, -2.21),
               (1.560, -3.23)],
}
# A rotation reference applies within this of the LL Z it was taught at (the edge height
# changes along the dock: +1.15 px over the 12.6 mm from hole 1 to hole 2 on face A).
ROTATION_REF_LLZ_TOL_MM = 1.0
# Edge-height noise between frames at the same angle (0.36 px between the peg on the
# grabber and the peg seated in its hole, 2026-12-17): below this the rotation is "on".
ROTATION_NOISE_PX = 0.4


@dataclass
class Baseline:
    dock_y: float
    static: list[float]
    ll_z: float
    ll_rot: float
    t: float
    frame: str = ""
    # camera pose when taught (None for baselines taught before 2026-12-18)
    edge_slope_deg: float | None = None
    notch_period_px: float | None = None

    def matches(self, positions: dict[str, Any]) -> bool:
        return all(
            positions.get(k) is not None and abs(positions[k] - getattr(self, k)) <= tol
            for k, tol in POSE_TOL.items()
        )


@dataclass
class Template:
    key: str
    profile: list[float]
    ll_z: float
    ll_rot: float
    t: float
    frame: str = ""
    edge_slope_deg: float | None = None
    notch_period_px: float | None = None


@dataclass
class RotationRef:
    face: str
    dock_y: float
    ll_rot: float
    ll_z: float
    t: float
    frame: str = ""
    note: str = ""
    edge_slope_deg: float | None = None
    notch_period_px: float | None = None


@dataclass
class VisionStore:
    """Baselines, templates and rotation references, persisted as JSON in ``data_dir``."""

    path: Path
    baselines: list[Baseline] = field(default_factory=list)
    templates: dict[str, Template] = field(default_factory=dict)
    rotation_refs: dict[str, RotationRef] = field(default_factory=dict)
    # last reliable camera offset {dx, dy, score, t, frame}; None: never measured
    camera_offset: dict[str, Any] | None = None
    # zoom reference re-taught after a camera change (2026-12-21): {notch_period_px
    # (angle-corrected to the pivot), raw_period_px, ll_rot, ll_z, t, frame, note};
    # None: compare with the 2026-12-17 calibration
    zoom_ref: dict[str, Any] | None = None
    # a reliable offset that moved beyond the hold, waiting for a second frame to
    # confirm it (in memory only)
    camera_offset_pending: dict[str, Any] | None = None

    @classmethod
    def load(cls, path: Path) -> "VisionStore":
        store = cls(path)
        if path.exists():
            raw = json.loads(path.read_text())
            store.baselines = [Baseline(**b) for b in raw.get("baselines", [])]
            store.templates = {k: Template(**t) for k, t in raw.get("templates", {}).items()}
            store.rotation_refs = {k: RotationRef(**r)
                                   for k, r in raw.get("rotation_refs", {}).items()}
            store.camera_offset = raw.get("camera_offset")
            store.zoom_ref = raw.get("zoom_ref")
        return store

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            "baselines": [asdict(b) for b in self.baselines],
            "templates": {k: asdict(t) for k, t in self.templates.items()},
            "rotation_refs": {k: asdict(r) for k, r in self.rotation_refs.items()},
            "camera_offset": self.camera_offset,
            "zoom_ref": self.zoom_ref,
        }))

    def baseline_for(self, positions: dict[str, Any]) -> Baseline | None:
        found = [b for b in self.baselines if b.matches(positions)]
        return max(found, key=lambda b: b.t) if found else None


class VisionService:
    def __init__(self, camera: FrameSource, data_dir: Path,
                 geometry: llcam.LLCamGeometry = llcam.GEOMETRY,
                 clearance_mm: float = 4.5, preparer=None) -> None:
        self.camera = camera
        # JPEG bytes -> deskewed frame (tests feed already-deskewed fixtures).
        self.prepare = preparer or (lambda jpeg: llcam.prepare(jpeg, geometry))
        self.data_dir = Path(data_dir)
        self.geometry = geometry
        self.clearance_mm = clearance_mm
        self.store = VisionStore.load(self.data_dir / "vision_store.json")
        # A camera_ref.png in data_dir overrides the packaged calibration patch.
        self.camera_ref = llcam.load_camera_ref(
            self.data_dir / "camera_ref.png" if (self.data_dir / "camera_ref.png").exists()
            else None)

    def register(self, img: np.ndarray, frame: str = "") -> tuple[np.ndarray, dict[str, Any]]:
        """Measure the camera offset of a deskewed frame and shift it back into the
        calibration pose. Returns the registered frame and the offset reading."""
        if not isinstance(img, np.ndarray) or img.ndim != 2:  # test doubles
            return img, {"source": "none", "reliable": False, "dx": 0.0, "dy": 0.0}
        reading, (dx, dy) = camera_offset_reading(img, self.camera_ref, self.store,
                                                  self.geometry)
        if reading.get("updated"):
            self.store.camera_offset = {"dx": round(dx, 3), "dy": round(dy, 3),
                                        "score": reading["score"], "t": time.time(),
                                        "frame": frame}
            if self.store.path is not None:
                self.store.save()
        return llcam.register(img, dx, dy, self.geometry), reading

    # --- capture ----------------------------------------------------------------------

    def _capture(self, label: str) -> tuple[np.ndarray, str]:
        jpeg = self.camera.grab_jpeg()
        return self.prepare(jpeg), self._save_frame(jpeg, label)

    def _save_frame(self, jpeg: bytes, label: str) -> str:
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        day = self.data_dir / "frames" / time.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in label)[:60]
        path = day / f"{stamp}_{safe}.jpg"
        path.write_bytes(jpeg)
        return str(path)

    def _record(self, obs: dict[str, Any]) -> None:
        log = self.data_dir / "observations.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(obs, default=_jsonable) + "\n")

    # --- teach ------------------------------------------------------------------------

    def set_baseline(self, state: MachineState, label: str = "baseline") -> dict[str, Any]:
        """Teach the dock rest position for the current pose. Grabber must be parked."""
        z = state.positions.get("grabber_z")
        parked = state.flags.get("grabber_parked") is True or (
            z is not None and z <= self.clearance_mm)
        if not parked:
            raise ValueError("take the dock baseline with the grabber parked "
                             f"(grabber Z {z}); a touching grabber hides the contact lift")
        img, path = self._capture(label)
        img, _ = self.register(img, path)
        edge = llcam.dock_edge(img, self.geometry)
        if edge.y is None:
            raise ValueError("no dock underside in view; move the dock over the grabber first")
        pos = state.positions
        cam = llcam.camera_pose(img, self.geometry)
        b = Baseline(edge.y, llcam.static_profile(img, self.geometry).tolist(),
                     float(pos["ll_z"]), float(pos["ll_rot"]), time.time(), path,
                     cam.edge.slope_deg, cam.notch.period_px)
        self.store.baselines = [x for x in self.store.baselines if not x.matches(pos)] + [b]
        self.store.save()
        return {"dock_y": b.dock_y, "ll_z": b.ll_z, "ll_rot": b.ll_rot, "frame": path,
                "edge_slope_deg": b.edge_slope_deg, "notch_period_px": b.notch_period_px}

    def teach_template(self, key: str, state: MachineState) -> dict[str, Any]:
        img, path = self._capture(f"template_{key}")
        img, _ = self.register(img, path)
        pos = state.positions
        cam = llcam.camera_pose(img, self.geometry)
        t = Template(key, llcam.align_profile(img, self.geometry).tolist(),
                     float(pos["ll_z"]), float(pos["ll_rot"]), time.time(), path,
                     cam.edge.slope_deg, cam.notch.period_px)
        self.store.templates[key] = t
        self.store.save()
        return {"key": key, "ll_z": t.ll_z, "ll_rot": t.ll_rot, "frame": path}

    def teach_rotation_ref(self, face: str, state: MachineState,
                           note: str = "") -> dict[str, Any]:
        """Teach the dock edge height at the ll_rot known to work for ``face``.

        ``face`` is the key, per hole where possible (``face_a.hole2``): the reading picks
        the reference taught nearest the current LL Z. Grabber parked (nothing may touch
        the dock) and the dock over the grabber axis. Teach it at an angle the grabber has
        actually passed the flange at, approached from the sweep side with the ll_rot
        backlash taken up (overtravel first), and say in ``note`` what was in the hole."""
        z = state.positions.get("grabber_z")
        if z is None or z > self.clearance_mm:
            raise ValueError(f"teach the rotation reference with the grabber parked (grabber Z {z})")
        img, path = self._capture(f"rotation_ref_{face}")
        img, _ = self.register(img, path)
        edge = llcam.dock_edge(img, self.geometry)
        if edge.y is None or not edge.over_axis:
            raise ValueError("the dock must be over the grabber axis, with its underside in view")
        pos = state.positions
        cam = llcam.camera_pose(img, self.geometry)
        r = RotationRef(face, edge.y, float(pos["ll_rot"]), float(pos["ll_z"]), time.time(),
                        path, note, cam.edge.slope_deg, cam.notch.period_px)
        self.store.rotation_refs[face] = r
        self.store.save()
        return asdict(r)

    def teach_zoom_ref(self, state: MachineState, note: str = "") -> dict[str, Any]:
        """Re-teach the zoom reference after the camera was moved (knocked, re-aimed):
        the notch period of this frame, corrected to the pivot angle, becomes what later
        frames are compared with. Grabber parked, dock over the axis near face A's pass
        angle (the notches must be in view). Does not change the windows, baselines,
        templates or references; ``zoom_vs_calibration`` keeps reporting the scale
        against the 2026-12-17 calibration they were taught in."""
        z = state.positions.get("grabber_z")
        if z is None or z > self.clearance_mm:
            raise ValueError(f"teach the zoom reference with the grabber parked (grabber Z {z})")
        rot = state.positions.get("ll_rot")
        factor, d, extrap = llcam.zoom_angle_factor(rot, self.geometry)
        if d is None or extrap:
            raise ValueError(f"teach the zoom reference near face A's pass angle "
                             f"({self.geometry.zoom_angle_pivot_deg:g}); ll_rot is {rot}")
        img, path = self._capture("zoom_ref")
        img, _ = self.register(img, path)
        cam = llcam.camera_pose(img, self.geometry)
        if cam.notch.period_px is None:
            raise ValueError("no dock notches in view (notch score "
                             f"{cam.notch.score:.2f}); move the dock over the grabber first")
        period = cam.notch.period_px / factor
        vs_cal = period / self.geometry.notch_period_ref_px - 1.0
        if abs(vs_cal) > self.geometry.max_zoom_vs_calibration:
            raise ValueError(f"zoom {100 * vs_cal:+.2f} % vs the calibration is beyond "
                             f"±{100 * self.geometry.max_zoom_vs_calibration:g} %: the "
                             "windows need re-checking before a new reference is taught")
        self.store.zoom_ref = {
            "notch_period_px": round(period, 3), "raw_period_px": round(cam.notch.period_px, 3),
            "ll_rot": float(rot), "ll_z": float(state.positions.get("ll_z") or 0.0),
            "zoom_vs_calibration": round(1.0 + vs_cal, 5), "t": time.time(),
            "frame": path, "note": note,
            "previous": self.store.zoom_ref,
        }
        self.store.save()
        out = dict(self.store.zoom_ref)
        out.pop("previous", None)
        return out

    # --- observe ----------------------------------------------------------------------

    def observe(self, state: MachineState, label: str = "observe",
                gripper_cmd_open: bool | None = None) -> dict[str, Any]:
        if gripper_cmd_open is None:
            gripper_cmd_open = state.flags.get("gripper_open_cmd")
        img, path = self._capture(label)
        img, offset = self.register(img, path)
        obs = analyse(img, state, self.store, self.geometry, gripper_cmd_open,
                      parked_mm=self.clearance_mm, offset=offset)
        obs.update(t=time.time(), frame=path, label=label)
        self._record(obs)
        return obs

    def metrics_now(self, state: MachineState) -> dict[str, float]:
        """The settle metrics of one frame, not saved (the "before" of a move)."""
        jpeg = self.camera.grab_jpeg()
        img, offset = self.register(self.prepare(jpeg))
        return settle_metrics(analyse(img, state, self.store, self.geometry,
                                      state.flags.get("gripper_open_cmd"),
                                      parked_mm=self.clearance_mm, offset=offset))

    def observe_settled(self, state: MachineState, label: str = "observe",
                        gripper_cmd_open: bool | None = None,
                        before: dict[str, float] | None = None,
                        spec: "SettleSpec | None" = None,
                        clock=time.monotonic, sleep=time.sleep) -> dict[str, Any]:
        """Observe once the image has settled after a move, judged from the frames.

        Polls the camera, skipping repeated frames (the BCS server hands out the latest
        frame, which can be the same one twice). Settled when the last
        ``spec.stable_frames`` new frames agree within the metric tolerances (dock edge,
        prong x, grabber height from the image) and either the reading has moved away
        from ``before`` (the pre-move frame) or ``spec.quiet_s`` has passed: a lagging
        camera keeps showing the pre-move image, which also looks stable. The last frame
        is analysed, saved and returned with ``settle`` (settled, reason, seconds, frames,
        trace, edge_mean over the stable frames).
        """
        spec = spec or SettleSpec()
        if gripper_cmd_open is None:
            gripper_cmd_open = state.flags.get("gripper_open_cmd")
        t0 = clock()
        last_jpeg: bytes | None = None
        frames: list[tuple[float, dict[str, float], bytes, dict[str, Any]]] = []
        grabs = 0
        changed = before is None
        settled, reason = False, "timeout"
        while True:
            jpeg = self.camera.grab_jpeg()
            grabs += 1
            now = clock() - t0
            if jpeg != last_jpeg:
                last_jpeg = jpeg
                img, offset = self.register(self.prepare(jpeg))
                obs = analyse(img, state, self.store, self.geometry,
                              gripper_cmd_open, parked_mm=self.clearance_mm, offset=offset)
                m = settle_metrics(obs)
                frames.append((now, m, jpeg, obs))
                if before is not None and _differs(m, before):
                    changed = True
            recent = frames[-spec.stable_frames:]
            if len(recent) == spec.stable_frames and _agree([f[1] for f in recent]):
                if changed:
                    settled = True
                    reason = ("stable" if before is None
                              else "changed since the pre-move frame, then stable")
                elif now >= spec.quiet_s:
                    settled, reason = True, (
                        f"no change from the pre-move frame for {spec.quiet_s:g} s")
                if settled:
                    break
            if now >= spec.timeout_s:
                break
            sleep(spec.poll_s)

        t_last, _, jpeg, obs = frames[-1]
        stable = [f[1] for f in frames[-spec.stable_frames:]]
        edges = [m["edge_y"] for m in stable if "edge_y" in m]
        settle: dict[str, Any] = {
            "settled": settled, "reason": reason, "seconds": round(clock() - t0, 2),
            "grabs": grabs, "new_frames": len(frames),
            "trace": [{"t": round(t, 2), **{k: round(v, 3) for k, v in m.items()}}
                      for t, m, _, _ in frames[-12:]],
        }
        if before is not None:
            settle["before"] = {k: round(v, 3) for k, v in before.items()}
        if edges and len(edges) == len(stable):
            settle["edge_mean"] = round(float(np.mean(edges)), 3)
        if not settled:
            obs.setdefault("warnings", []).append(
                f"image did not settle within {spec.timeout_s:g} s: the numbers may be "
                "from a frame taken while (or before) the axis moved")
        obs["settle"] = settle
        obs.update(t=time.time(), frame=self._save_frame(jpeg, label), label=label)
        self._record(obs)
        return obs


@dataclass(frozen=True)
class SettleSpec:
    """When a post-move image counts as settled (Ron, 2026-12-17: "make the settling
    time based on observation"). The frame attached to a move used to be grabbed right
    after the readback and showed the pre-move dock (the camera lags the motion)."""

    poll_s: float = 0.25
    stable_frames: int = 3
    quiet_s: float = 5.0      # unchanged since the pre-move frame: accept after this
    timeout_s: float = 20.0


# Spread allowed among the stable frames, per metric (edge noise ≈0.1 px; prong x and the
# image grabber height are noisier). A move "changed" a metric when it differs from the
# pre-move frame by more than twice this.
SETTLE_TOL = {"edge_y": 0.2, "prong_x": 1.0, "z_image": 0.15}


def settle_metrics(obs: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    edge = obs.get("dock", {}).get("edge_y")
    if edge is not None:
        out["edge_y"] = float(edge)
    px = obs.get("gripper", {}).get("prong_x")
    if px is not None:
        out["prong_x"] = float(px)
    zi = obs.get("grabber", {}).get("z_image")
    if zi is not None:
        out["z_image"] = float(zi)
    return out


def _agree(ms: list[dict[str, float]]) -> bool:
    keys = set(ms[0])
    if any(set(m) != keys for m in ms):
        return False  # something came into or left view: still moving
    return all(max(m[k] for m in ms) - min(m[k] for m in ms) <= SETTLE_TOL[k] for k in keys)


def _differs(m: dict[str, float], before: dict[str, float]) -> bool:
    if set(m) != set(before):
        return True
    return any(abs(m[k] - before[k]) > 2 * SETTLE_TOL[k] for k in m)


def analyse(img: np.ndarray, state: MachineState, store: VisionStore,
            g: llcam.LLCamGeometry = llcam.GEOMETRY,
            gripper_cmd_open: bool | None = None,
            parked_mm: float = 4.5,
            offset: dict[str, Any] | None = None) -> dict[str, Any]:
    """Every measurement that applies to this frame and machine state.

    ``img`` should already be registered (:meth:`VisionService.register`); ``offset`` is
    that registration's reading, reported under ``camera.offset`` and folded into
    ``camera.ok``."""
    pos = state.positions
    z = pos.get("grabber_z")
    warnings: list[str] = []
    obs: dict[str, Any] = {"positions": dict(pos), "warnings": warnings}

    edge = llcam.dock_edge(img, g)
    dock: dict[str, Any] = {"edge_y": edge.y, "over_axis": edge.over_axis}
    base = store.baseline_for(pos)
    parked = z is not None and z <= parked_mm
    camera = camera_reading(llcam.camera_pose(img, g), g, base if parked else None,
                            ll_rot=pos.get("ll_rot"), zoom_ref=store.zoom_ref)
    if offset is not None:
        camera["offset"] = {k: v for k, v in offset.items() if k != "problems"}
        if offset.get("problems"):
            camera.setdefault("problems", []).extend(offset["problems"])
            camera["ok"] = False
        elif offset.get("reliable") and camera.get("ok") is None:
            camera["ok"] = True
        if offset.get("why"):
            warnings.append("camera offset not measured reliably (" + offset["why"]
                            + f"); using {offset['source'].replace('_', ' ')} "
                            f"({offset['dx']:+.1f}, {offset['dy']:+.1f}) px")
        lr = offset.get("lighting_ratio")
        if lr is not None and not (g.lighting_min_ratio <= lr <= g.lighting_max_ratio):
            warnings.append(f"lighting {lr:.2f}x the calibration frame: the edge, rim and "
                            "prong detectors may fail or read off")
    obs["camera"] = camera
    if camera.get("ok") is False:
        warnings.append("camera pose changed (" + "; ".join(camera["problems"]) + "): the "
                        "calibrated windows may no longer fit; numbers not trustworthy")
    if base is None:
        warnings.append("no dock baseline for this LL Z / LL rot: deflection not measured "
                        "(exchange_observe with set_baseline while parked)")
    else:
        # The frame is registered, so the baseline height applies as taught; the old
        # shading-patch check (static profile) is kept for the record only: it reacted
        # to the light and could not see a sideways camera shift (2026-12-21).
        static = llcam.camera_check(np.asarray(base.static), img, g)
        if edge.y is None:
            dock.update(deflection_mm=float("nan"), camera_ok=False)
            warnings.append("no dock underside in view: deflection not measured")
        else:
            up_px = base.dock_y - edge.y
            dock.update(deflection_mm=round(up_px / g.v_px_per_mm, 4),
                        camera_ok=camera.get("ok") is not False)
        dock["static_shift_px"] = round(static.shift_px, 2)
    obs["dock"] = dock

    if edge.y is not None:
        p = llcam.peg(img, edge.y, g)
        obs["peg"] = {
            "rim_px": p.rim_px,
            "seated": (p.rim_px is not None and p.rim_px <= g.rim_seated_max_px
                       and (p.pin_out_mm or 0) < 0.2),
            "pin_out_mm": None if p.pin_out_mm is None else round(p.pin_out_mm, 2),
            "released": p.released,
            "tip_gap_mm": None if p.tip_gap_mm is None else round(p.tip_gap_mm, 2),
        }

    if z is not None:
        pr = llcam.prong(img, z, edge.y, g)
        grip: dict[str, Any] = {"state": pr.state,
                                "prong_x": None if pr.x is None else round(pr.x, 1)}
        if gripper_cmd_open is not None and pr.state in ("open", "closed"):
            grip["agrees_with_command"] = (pr.state == "open") == gripper_cmd_open
            if not grip["agrees_with_command"]:
                warnings.append(f"camera sees the gripper {pr.state} but it was commanded "
                                f"{'open' if gripper_cmd_open else 'closed'}")
        obs["gripper"] = grip
        if pr.z_from_image is not None:
            obs["grabber"] = {"z_image": round(pr.z_from_image, 3), "z_readback": z,
                              "error_mm": round(pr.z_from_image - z, 3)}

    aligns = {}
    for key, t in store.templates.items():
        rot_delta = _angle_diff(pos.get("ll_rot"), t.ll_rot)
        if rot_delta is None or abs(rot_delta) > TEMPLATE_ROT_TOL:
            continue
        a = llcam.align(np.asarray(t.profile), img, g)
        aligns[key] = {"correction_mm": round(a.correction_mm, 4),
                       "score": round(a.score, 3), "trusted": a.trusted}
        if abs(rot_delta) > POSE_TOL["ll_rot"]:
            aligns[key]["readback_rot_delta_deg"] = round(rot_delta, 3)
    if aligns:
        obs["align"] = aligns

    face = face_at(pos.get("ll_rot"))
    if face is not None:
        obs["face"] = face
    rot = rotation_reading(edge.y, edge.over_axis, pos, store.rotation_refs, parked_mm)
    if rot is not None:
        obs["rotation"] = rot
    elif parked and edge.over_axis and edge.y is not None and pos.get("ll_rot") is not None:
        warnings.append(
            f"no rotation reference near ll_rot {pos['ll_rot']:.2f}"
            + (f" (face {face})" if face else "")
            + ": rotation not measured; sweep with the grabber parked, and teach one "
            "(teach_rotation_ref) once the grabber has passed this hole's flange")
    return obs


def camera_offset_reading(img: np.ndarray, ref: np.ndarray | None, store: VisionStore,
                          g: llcam.LLCamGeometry = llcam.GEOMETRY
                          ) -> tuple[dict[str, Any], tuple[float, float]]:
    """The camera offset to register ``img`` with, and what to report about it.

    The applied offset is the stored one while reliable measurements stay within
    ``cam_hold_px`` of it (``source: held``). A reliable measurement further away is
    ``pending`` until the next reliable frame confirms it (within the hold); then it is
    applied (``source: measured``, ``updated``: store it). One noisy frame (-0.98 px on
    2026-12-18) thus never moves the registration. An unreliable match keeps the stored
    offset (``source: last_reliable``), or none at all (``source: none``, i.e. 0, 0).
    ``problems`` (camera.ok False) when a reliable offset jumps by more than
    ``cam_max_jump_px`` from the last one (the camera was knocked during the run) or is
    beyond ``cam_max_compensation_px``."""
    prev = store.camera_offset
    if ref is None:
        dx, dy = (prev["dx"], prev["dy"]) if prev else (0.0, 0.0)
        return ({"source": "last_reliable" if prev else "none", "reliable": False,
                 "dx": dx, "dy": dy, "why": "no camera reference patch"}, (dx, dy))
    o = llcam.camera_offset(ref, img, g)
    out: dict[str, Any] = {
        "measured": [round(o.dx, 2), round(o.dy, 2)], "score": round(o.score, 3),
        "reliable": o.reliable,
        "lighting_ratio": None if o.lighting_ratio is None else round(o.lighting_ratio, 2),
    }
    problems: list[str] = []
    pend = store.camera_offset_pending
    if o.reliable and prev is not None \
            and np.hypot(o.dx - prev["dx"], o.dy - prev["dy"]) <= g.cam_hold_px:
        dx, dy = prev["dx"], prev["dy"]
        out["source"] = "held"
        store.camera_offset_pending = None
    elif o.reliable and (prev is None or (
            pend is not None
            and np.hypot(o.dx - pend["dx"], o.dy - pend["dy"]) <= g.cam_hold_px)):
        dx, dy = o.dx, o.dy
        out["source"] = "measured"
        out["updated"] = True
        store.camera_offset_pending = None
    elif o.reliable:
        dx, dy = prev["dx"], prev["dy"]
        out["source"] = "pending"
        out["pending"] = [round(o.dx, 2), round(o.dy, 2)]
        store.camera_offset_pending = {"dx": o.dx, "dy": o.dy}
        jump = float(np.hypot(o.dx - prev["dx"], o.dy - prev["dy"]))
        if jump > g.cam_max_jump_px:
            problems.append(f"camera shifted {jump:.1f} px since the last reliable "
                            f"offset ({prev['dx']:+.1f}, {prev['dy']:+.1f}) -> "
                            f"({o.dx:+.1f}, {o.dy:+.1f}): knocked during the run? "
                            "(applied once the next frame confirms it)")
    else:
        dx, dy = (prev["dx"], prev["dy"]) if prev else (0.0, 0.0)
        out["source"] = "last_reliable" if prev else "none"
        out["why"] = o.why
    if np.hypot(dx, dy) > g.cam_max_compensation_px:
        problems.append(f"camera offset ({dx:+.1f}, {dy:+.1f}) px is beyond the "
                        f"±{g.cam_max_compensation_px:g} px that registration can absorb")
    out.update(dx=round(dx, 2), dy=round(dy, 2))
    if problems:
        out["problems"] = problems
    return out, (dx, dy)


# Within this of a face's nominal exchange angle the observation is labelled with that
# face (the ll_rot readback may be offset by a degree or two, see FACE_EXCHANGE_ANGLES).
FACE_LABEL_TOL_DEG = 10.0


def face_at(ll_rot: float | None,
            angles: dict[str, float] | None = None) -> str | None:
    """Which face points down at the grabber at this ll_rot readback, if any."""
    if ll_rot is None:
        return None
    angles = FACE_EXCHANGE_ANGLES if angles is None else angles
    for k, a in angles.items():
        d = _angle_diff(ll_rot, a)
        if d is not None and abs(d) <= FACE_LABEL_TOL_DEG:
            return k
    return None


def camera_reading(pose: llcam.CameraPose, g: llcam.LLCamGeometry = llcam.GEOMETRY,
                   base: Baseline | None = None, ll_rot: float | None = None,
                   zoom_ref: dict[str, Any] | None = None) -> dict[str, Any]:
    """Roll and zoom of this frame, and whether they still match.

    The notch period is first corrected for the dock angle (``ll_rot``; the notches look
    closer together away from face A's pass angle, see
    :func:`llcam.zoom_angle_factor`). ``zoom_vs_calibration`` is then against the
    2026-12-17 calibration, and ``zoom`` against the re-taught ``zoom_ref`` when there is
    one (else the calibration): ``zoom`` beyond ``max_zoom_change`` means the camera
    moved since the reference; ``zoom_vs_calibration`` beyond ``max_zoom_vs_calibration``
    means the fixed windows may no longer fit. ``zoom_raw`` is the uncorrected ratio.
    ``roll_change_deg`` is the dock-underside slope against the one stored with the
    baseline of this pose, only with the grabber parked (``base`` given): the slope also
    depends on the dock pose and load. ``ok`` is False when any is out of tolerance, None
    when nothing could be measured."""
    out: dict[str, Any] = {}
    problems: list[str] = []
    checked = False
    if pose.zoom is not None:
        checked = True
        factor, d, extrap = llcam.zoom_angle_factor(ll_rot, g)
        period = pose.notch.period_px / factor
        vs_cal = period / g.notch_period_ref_px
        ref_period = (zoom_ref or {}).get("notch_period_px")
        zoom = period / ref_period if ref_period else vs_cal
        out.update(zoom=round(zoom, 5), zoom_vs_calibration=round(vs_cal, 5),
                   zoom_raw=round(pose.zoom, 5),
                   zoom_ref="taught" if ref_period else "calibration",
                   notch_period_px=round(pose.notch.period_px, 2),
                   px_per_mm_dock=round(pose.px_per_mm_dock, 3))
        if d is not None:
            out["zoom_angle_delta_deg"] = round(d, 3)
            if extrap:
                out["zoom_angle_extrapolated"] = True
        if abs(zoom - 1.0) > g.max_zoom_change:
            what = "the taught zoom reference" if ref_period else "calibration"
            problems.append(f"zoom {100 * (zoom - 1):+.2f} % vs {what} "
                            f"(limit ±{100 * g.max_zoom_change:g} %)")
        elif ref_period and abs(vs_cal - 1.0) > g.max_zoom_vs_calibration:
            problems.append(f"zoom {100 * (vs_cal - 1):+.2f} % vs calibration "
                            f"(limit ±{100 * g.max_zoom_vs_calibration:g} %)")
    if pose.edge.valid:
        out.update(edge_slope_deg=round(pose.edge.slope_deg, 4),
                   edge_rms_px=round(pose.edge.rms_px, 3))
        if base is not None and base.edge_slope_deg is not None:
            checked = True
            change = pose.edge.slope_deg - base.edge_slope_deg
            out["roll_change_deg"] = round(change, 4)
            if abs(change) > g.max_roll_change_deg:
                problems.append(f"roll {change:+.3f}° vs the baseline of this pose "
                                f"(limit ±{g.max_roll_change_deg:g}°)")
    out["ok"] = (not problems) if checked else None
    if problems:
        out["problems"] = problems
    return out


def _angle_diff(a: float | None, b: float) -> float | None:
    """a - b wrapped into [-180, 180)."""
    if a is None:
        return None
    return (a - b + 180.0) % 360.0 - 180.0


def rotation_reading(edge_y: float | None, over_axis: bool, pos: dict[str, Any],
                     refs: dict[str, RotationRef], parked_mm: float = 4.5,
                     curves: dict[str, list[tuple[float, float]]] | None = None,
                     ) -> dict[str, Any] | None:
    """Dock edge height against the rotation reference of the nearest face.

    Only with the grabber parked (nothing touching the dock) and the dock over the axis.
    ``dy_px`` > 0: the edge is lower in the image than at the reference. On the
    provisional face A curve that means ll_rot is on the -270 side of the good angle.
    ``est_offset_deg`` (physical rotation minus the good angle) only inside the
    calibrated range; ``suggest_ll_rot`` is the readback that should put it back.
    """
    curves = ROTATION_CURVES if curves is None else curves
    z = pos.get("grabber_z")
    rot = pos.get("ll_rot")
    if edge_y is None or not over_axis or not refs or z is None or z > parked_mm or rot is None:
        return None
    picked = _pick_rotation_ref(refs, rot, pos.get("ll_z"))
    if picked is None:
        return None
    face, ref, dz = picked
    readback_delta = _angle_diff(rot, ref.ll_rot)
    dy = float(edge_y) - float(ref.dock_y)
    out: dict[str, Any] = {
        "face": face, "ref_ll_rot": round(ref.ll_rot, 3), "ref_dock_y": round(ref.dock_y, 2),
        "ref_ll_z": round(ref.ll_z, 3),
        "dy_px": round(dy, 2), "dy_mm": round(dy / 14.5, 3),
        "readback_delta_deg": round(readback_delta, 3),
        "within_noise": bool(abs(dy) <= ROTATION_NOISE_PX),
    }
    if dz is None or abs(dz) > ROTATION_REF_LLZ_TOL_MM:
        out["ref_ll_z_mismatch"] = True
        out["note"] = (
            f"no rotation reference within {ROTATION_REF_LLZ_TOL_MM:g} mm of this LL Z "
            f"(nearest: {face} at {ref.ll_z:.2f}); the dock edge is not parallel to the LL Z "
            "travel, so dy is biased: sweep, and teach a reference for this hole "
            "(teach_rotation_ref, e.g. face_a.hole2) once the grabber has passed its flange")
        return out
    est = _invert_curve(curves.get(face.split(".")[0]), dy)
    if abs(dy) <= ROTATION_NOISE_PX:
        out["est_offset_deg"] = 0.0
    elif est is not None:
        out["est_offset_deg"] = round(float(est), 2)
    else:
        out["note"] = ("edge outside the calibrated range of the rotation curve (or none for "
                       "this face): sweep ll_rot with the grabber parked to map it")
    if "est_offset_deg" in out:
        out["suggest_ll_rot"] = round(float(rot) - out["est_offset_deg"], 2)
        out["provisional"] = True
    return out


def _pick_rotation_ref(refs: dict[str, RotationRef], rot: float, ll_z: float | None,
                       ) -> tuple[str, RotationRef, float | None] | None:
    """The reference for this pose: same face (within 30 deg of its ll_rot), nearest in
    LL Z. Returns (key, ref, ll_z difference or None) or None when no face is near."""
    near = [(k, r) for k, r in refs.items() if abs(_angle_diff(rot, r.ll_rot)) <= 30.0]
    if not near:
        return None
    if ll_z is None:
        k, r = min(near, key=lambda kv: abs(_angle_diff(rot, kv[1].ll_rot)))
        return k, r, None
    k, r = min(near, key=lambda kv: (abs(float(ll_z) - kv[1].ll_z),
                                     abs(_angle_diff(rot, kv[1].ll_rot))))
    return k, r, float(ll_z) - r.ll_z


def _invert_curve(curve: list[tuple[float, float]] | None, dy: float) -> float | None:
    """Angle offset for an edge change, by linear interpolation; None outside the range."""
    if not curve or len(curve) < 2:
        return None
    pts = sorted(curve)
    for (a0, y0), (a1, y1) in zip(pts, pts[1:]):
        lo, hi = min(y0, y1), max(y0, y1)
        if lo <= dy <= hi and y1 != y0:
            return a0 + (dy - y0) * (a1 - a0) / (y1 - y0)
    return None


def summary_line(obs: dict[str, Any]) -> str:
    """One line for the outcome dialog."""
    if "error" in obs:
        return f"Camera: unavailable ({obs['error']})"
    parts = []
    dock = obs.get("dock", {})
    if dock.get("edge_y") is None:
        parts.append("no dock in view")
    elif "deflection_mm" in dock:
        parts.append(f"dock {dock['deflection_mm']:+.3f} mm")
    grip = obs.get("gripper", {})
    if grip.get("state") in ("open", "closed"):
        parts.append(f"gripper {grip['state']}")
    gr = obs.get("grabber")
    if gr:
        parts.append(f"grabber {gr['z_image']:.2f} mm by image")
    cam = obs.get("camera") or {}
    if cam.get("ok") is False:
        parts.append("CAMERA POSE CHANGED: " + "; ".join(cam.get("problems", [])))
    rot = obs.get("rotation")
    if rot:
        est = rot.get("est_offset_deg")
        parts.append(f"rotation edge {rot['dy_px']:+.1f} px vs {rot['face']} ref"
                     + ("" if est is None else f" (≈{est:+.2f}°)"))
    peg = obs.get("peg", {})
    if peg.get("released"):
        parts.append(f"pin clear of dock by {peg['tip_gap_mm']:.2f} mm")
    elif peg.get("pin_out_mm"):
        parts.append(f"pin out {peg['pin_out_mm']:.1f} mm")
    elif peg.get("rim_px") is not None:
        parts.append(f"flange rim {peg['rim_px']} px" + (" (seated?)" if peg.get("seated") else ""))
    return "Camera: " + (", ".join(parts) or "nothing measurable")


# --- guards ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GuardSpec:
    """When a queue must stop, from the camera.

    ``max_deflection_mm``: |dock deflection| beyond this stops (normal grabs reached
    +0.25 at the grip and -0.14 while pulling on 2026-12-17).
    ``max_deflection_step_mm``: the dock moving this much further from its baseline since
    the previous observation stops (new contact or a snag: the wrong-angle collision was
    +0.15 in one step; a stuck pin drags it down). Movement back toward the baseline (the
    dock relaxing when the grabber comes off the seat, -0.21 on 2026-12-18) does not
    count; across zero only the part beyond zero does (+0.20 -> -0.15 is 0.15).
    ``max_grabber_error_mm``: image vs readback grabber height.
    ``stop_when``: conditions that end the queue as *reached*: "seated", "released",
    "gripper_open", "gripper_closed", "dock_clear".
    ``require_camera``: stop when no observation could be made.
    """

    max_deflection_mm: float | None = 0.35
    max_deflection_step_mm: float | None = 0.08
    max_grabber_error_mm: float | None = 0.4
    stop_when: tuple[str, ...] = ()
    require_camera: bool = True

    @classmethod
    def from_args(cls, raw: dict[str, Any] | None) -> "GuardSpec":
        raw = dict(raw or {})
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(raw) - known
        if unknown:
            raise ValueError(f"unknown guard fields: {sorted(unknown)}")
        if "stop_when" in raw:
            bad = set(raw["stop_when"]) - set(STOP_CONDITIONS)
            if bad:
                raise ValueError(f"unknown stop_when: {sorted(bad)}")
            raw["stop_when"] = tuple(raw["stop_when"])
        return cls(**raw)


def _seated(o):
    return bool(o.get("peg", {}).get("seated"))


def _released(o):
    return bool(o.get("peg", {}).get("released"))


STOP_CONDITIONS = {
    "seated": _seated,
    "released": _released,
    "gripper_open": lambda o: o.get("gripper", {}).get("state") == "open",
    "gripper_closed": lambda o: o.get("gripper", {}).get("state") == "closed",
    "dock_clear": lambda o: o.get("dock", {}).get("over_axis") is False,
}


def deflection_growth(prev: float, new: float) -> float:
    """How much further from the baseline the dock moved: |new| - |prev| on the same side,
    |new| after crossing zero (the part beyond zero), never negative."""
    if prev * new >= 0:
        return max(0.0, abs(new) - abs(prev))
    return abs(new)


# What tripped a guard, for callers that act differently on each (supervised runs trip the
# emergency stop on some and only pause on others):
#   camera_unavailable  no observation could be made
#   camera_moved        the camera itself moved: zoom changed, the camera offset jumped
#                       (knocked mid-run) or is beyond compensation, or the dock edge is
#                       not in view (deflection not measured)
#   camera_roll         only the roll check failed. The roll is read from the dock edge,
#                       so the dock turning within the ll_rot backlash also trips it
#                       (2026-12-18, twice, with the camera untouched)
#   deflection_total    |deflection| beyond max_deflection_mm
#   deflection_step     the dock moved further from its baseline than
#                       max_deflection_step_mm in one step (new contact or a snag)
#   grabber_error       image vs readback grabber height
#   reached             a stop_when condition: the normal end of a queue
GUARD_KINDS = ("camera_unavailable", "camera_moved", "camera_roll", "deflection_total",
               "deflection_step", "grabber_error", "reached")


def _camera_moved(cam: dict[str, Any]) -> bool:
    """Pose problems beyond the roll check, the only one the dock itself can fake."""
    return any(not str(p).startswith("roll") for p in cam.get("problems", []))


def classify_guard(obs: dict[str, Any] | None, spec: GuardSpec,
                   previous: dict[str, Any] | None = None) -> tuple[str | None, str | None]:
    """``(kind, message)`` of the first guard condition that trips, or ``(None, None)``.

    ``kind`` is one of :data:`GUARD_KINDS`; :func:`check_guard` returns the message."""
    if obs is None or "error" in obs:
        why = (obs or {}).get("error", "no observation")
        if spec.require_camera:
            return "camera_unavailable", f"camera unavailable: {why}"
        return None, None
    dock = obs.get("dock", {})
    d = dock.get("deflection_mm")
    cam = obs.get("camera") or {}
    if cam.get("ok") is False and spec.require_camera:
        kind = "camera_moved" if _camera_moved(cam) else "camera_roll"
        return kind, "camera pose changed: " + "; ".join(cam.get("problems", []))
    if d is not None and dock.get("camera_ok") is False and spec.require_camera:
        return ("camera_moved",
                "camera check failed (moved or exposure changed); deflection not trustworthy")
    if d is not None and spec.max_deflection_mm is not None and abs(d) > spec.max_deflection_mm:
        return ("deflection_total",
                f"dock deflection {d:+.3f} mm beyond ±{spec.max_deflection_mm} mm")
    prev_d = (previous or {}).get("dock", {}).get("deflection_mm")
    if (d is not None and prev_d is not None and spec.max_deflection_step_mm is not None
            and deflection_growth(prev_d, d) > spec.max_deflection_step_mm):
        return ("deflection_step",
                f"dock deflection changed {d - prev_d:+.3f} mm in one step, "
                f"{deflection_growth(prev_d, d):.3f} mm further from its baseline "
                f"(new contact or snag; limit {spec.max_deflection_step_mm} mm)")
    err = obs.get("grabber", {}).get("error_mm")
    if err is not None and spec.max_grabber_error_mm is not None \
            and abs(err) > spec.max_grabber_error_mm:
        return "grabber_error", f"grabber is {err:+.2f} mm from its readback in the image"
    for name in spec.stop_when:
        if STOP_CONDITIONS[name](obs):
            return "reached", f"reached: {name}"
    return None, None


def check_guard(obs: dict[str, Any] | None, spec: GuardSpec,
                previous: dict[str, Any] | None = None) -> str | None:
    return classify_guard(obs, spec, previous)[1]


def _jsonable(v: Any) -> Any:
    if isinstance(v, (np.floating, np.integer)):
        return v.item()
    if isinstance(v, np.ndarray):
        return v.tolist()
    return str(v)


class QueueGuard:
    """Guard for ``CommissioningSession.propose_sequence`` from a :class:`GuardSpec`.

    Reads the observation the session attached to each executed action and remembers
    the last good one, so a sudden change in deflection between steps is caught.
    """

    def __init__(self, spec: GuardSpec) -> None:
        self.spec = spec
        self.previous: dict[str, Any] | None = None
        self.last_kind: str | None = None  # GUARD_KINDS entry of the last trip, or None

    def prime(self, obs: dict[str, Any] | None) -> None:
        if obs is not None and "error" not in obs:
            self.previous = obs

    async def __call__(self, record: dict[str, Any]) -> str | None:
        obs = record.get("vision")
        self.last_kind, reason = classify_guard(obs, self.spec, self.previous)
        self.prime(obs)
        return reason
