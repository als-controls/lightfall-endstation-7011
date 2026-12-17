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
  hole's pin is engaged on the grabber (it is aligned by definition).

:func:`check_guard` turns an observation into a reason to stop a queue.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from lightfall_endstation_7011.exchange.interlocks import MachineState
from lightfall_endstation_7011.exchange.vision import llcam


class FrameSource(Protocol):
    def grab_jpeg(self) -> bytes: ...


# Pose tolerance for using a baseline or template taught at another pose.
POSE_TOL = {"ll_z": 0.05, "ll_rot": 0.05}


@dataclass
class Baseline:
    dock_y: float
    static: list[float]
    ll_z: float
    ll_rot: float
    t: float
    frame: str = ""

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


@dataclass
class VisionStore:
    """Baselines and templates, persisted as JSON in ``data_dir``."""

    path: Path
    baselines: list[Baseline] = field(default_factory=list)
    templates: dict[str, Template] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "VisionStore":
        store = cls(path)
        if path.exists():
            raw = json.loads(path.read_text())
            store.baselines = [Baseline(**b) for b in raw.get("baselines", [])]
            store.templates = {k: Template(**t) for k, t in raw.get("templates", {}).items()}
        return store

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            "baselines": [asdict(b) for b in self.baselines],
            "templates": {k: asdict(t) for k, t in self.templates.items()},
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

    # --- capture ----------------------------------------------------------------------

    def _capture(self, label: str) -> tuple[np.ndarray, str]:
        jpeg = self.camera.grab_jpeg()
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        day = self.data_dir / "frames" / time.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in label)[:60]
        path = day / f"{stamp}_{safe}.jpg"
        path.write_bytes(jpeg)
        return self.prepare(jpeg), str(path)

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
        edge = llcam.dock_edge(img, self.geometry)
        if edge.y is None:
            raise ValueError("no dock underside in view; move the dock over the grabber first")
        pos = state.positions
        b = Baseline(edge.y, llcam.static_profile(img, self.geometry).tolist(),
                     float(pos["ll_z"]), float(pos["ll_rot"]), time.time(), path)
        self.store.baselines = [x for x in self.store.baselines if not x.matches(pos)] + [b]
        self.store.save()
        return {"dock_y": b.dock_y, "ll_z": b.ll_z, "ll_rot": b.ll_rot, "frame": path}

    def teach_template(self, key: str, state: MachineState) -> dict[str, Any]:
        img, path = self._capture(f"template_{key}")
        pos = state.positions
        t = Template(key, llcam.align_profile(img, self.geometry).tolist(),
                     float(pos["ll_z"]), float(pos["ll_rot"]), time.time(), path)
        self.store.templates[key] = t
        self.store.save()
        return {"key": key, "ll_z": t.ll_z, "ll_rot": t.ll_rot, "frame": path}

    # --- observe ----------------------------------------------------------------------

    def observe(self, state: MachineState, label: str = "observe",
                gripper_cmd_open: bool | None = None) -> dict[str, Any]:
        if gripper_cmd_open is None:
            gripper_cmd_open = state.flags.get("gripper_open_cmd")
        img, path = self._capture(label)
        obs = analyse(img, state, self.store, self.geometry, gripper_cmd_open)
        obs.update(t=time.time(), frame=path, label=label)
        self._record(obs)
        return obs


def analyse(img: np.ndarray, state: MachineState, store: VisionStore,
            g: llcam.LLCamGeometry = llcam.GEOMETRY,
            gripper_cmd_open: bool | None = None) -> dict[str, Any]:
    """Every measurement that applies to this frame and machine state."""
    pos = state.positions
    z = pos.get("grabber_z")
    warnings: list[str] = []
    obs: dict[str, Any] = {"positions": dict(pos), "warnings": warnings}

    edge = llcam.dock_edge(img, g)
    dock: dict[str, Any] = {"edge_y": edge.y, "over_axis": edge.over_axis}
    base = store.baseline_for(pos)
    if base is None:
        warnings.append("no dock baseline for this LL Z / LL rot: deflection not measured "
                        "(exchange_observe with set_baseline while parked)")
    else:
        d = llcam.deflection(base.dock_y, np.asarray(base.static), img, g)
        dock.update(deflection_mm=round(d.up_mm, 4), camera_ok=d.valid,
                    camera_shift_px=round(d.camera_shift_px, 2))
        if not d.valid:
            warnings.append("camera moved or exposure changed since the baseline: "
                            "deflection not trustworthy")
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
        if abs(t.ll_rot - (pos.get("ll_rot") or 0.0)) > POSE_TOL["ll_rot"]:
            continue
        a = llcam.align(np.asarray(t.profile), img, g)
        aligns[key] = {"correction_mm": round(a.correction_mm, 4),
                       "score": round(a.score, 3), "trusted": a.trusted}
    if aligns:
        obs["align"] = aligns
    return obs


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
    ``max_deflection_step_mm``: a change this big since the previous observation stops
    (new contact or a snag: the wrong-angle collision was +0.15 in one step).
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


def check_guard(obs: dict[str, Any] | None, spec: GuardSpec,
                previous: dict[str, Any] | None = None) -> str | None:
    if obs is None or "error" in obs:
        why = (obs or {}).get("error", "no observation")
        return f"camera unavailable: {why}" if spec.require_camera else None
    dock = obs.get("dock", {})
    d = dock.get("deflection_mm")
    if d is not None and dock.get("camera_ok") is False and spec.require_camera:
        return "camera check failed (moved or exposure changed); deflection not trustworthy"
    if d is not None and spec.max_deflection_mm is not None and abs(d) > spec.max_deflection_mm:
        return f"dock deflection {d:+.3f} mm beyond ±{spec.max_deflection_mm} mm"
    prev_d = (previous or {}).get("dock", {}).get("deflection_mm")
    if (d is not None and prev_d is not None and spec.max_deflection_step_mm is not None
            and abs(d - prev_d) > spec.max_deflection_step_mm):
        return (f"dock deflection changed {d - prev_d:+.3f} mm in one step "
                f"(new contact or snag; limit {spec.max_deflection_step_mm} mm)")
    err = obs.get("grabber", {}).get("error_mm")
    if err is not None and spec.max_grabber_error_mm is not None \
            and abs(err) > spec.max_grabber_error_mm:
        return f"grabber is {err:+.2f} mm from its readback in the image"
    for name in spec.stop_when:
        if STOP_CONDITIONS[name](obs):
            return f"reached: {name}"
    return None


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

    def prime(self, obs: dict[str, Any] | None) -> None:
        if obs is not None and "error" not in obs:
            self.previous = obs

    async def __call__(self, record: dict[str, Any]) -> str | None:
        obs = record.get("vision")
        reason = check_guard(obs, self.spec, self.previous)
        self.prime(obs)
        return reason
