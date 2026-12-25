"""Exchanger hardware map and commissioning limits.

Everything here is a *commissioning* default: conservative, and meant to be relaxed as
the trust log (see :mod:`.journal`) shows a step behaving. Values Ron confirmed are
marked; the rest come from the recordings and are flagged as such.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Axis:
    """One motor. ``record`` is the EPICS motor record; ``bcs`` its BCS alias."""

    key: str
    label: str
    record: str
    bcs: str
    units: str
    max_step: float  # largest single approved move during commissioning
    tolerance: float  # readback must land within this of the target


@dataclass(frozen=True)
class Command:
    """A one-shot EPS request: write 1 to ``pv``."""

    key: str
    label: str
    pv: str


# Ron, 2026-12-08: BCS alias -> ACR9000 motor record.
AXES: dict[str, Axis] = {
    a.key: a
    for a in (
        Axis("ll_z", "Dock horizontal (LL Z)", "BL701:acr01:m3",
             "BCS701:SampleLoadlockZ", "mm", max_step=15.0, tolerance=0.05),
        Axis("ll_rot", "Dock rotation", "BL701:acr01:m4",
             "BCS701:SampleLoadlockHorizontalRotation", "deg", max_step=95.0, tolerance=0.2),
        Axis("grabber_rot", "Grabber rotation", "BL701:acr01:m5",
             "BCS701:SampleVerticalRotation", "deg", max_step=10.0, tolerance=0.2),
        Axis("grabber_z", "Grabber vertical", "BL701:acr01:m6",
             "BCS701:SampleVerticalTranslate", "mm", max_step=30.0, tolerance=0.05),
        Axis("theta", "Sample theta", "BL701:acr01:m7",
             "BCS701:SampleRotateSteppertheta", "deg", max_step=190.0, tolerance=0.1),
    )
}

# EPS requests (BL0701ES1_EPS.bob; VVR1104 names from Ron).
COMMANDS: dict[str, Command] = {
    c.key: c
    for c in (
        Command("gripper_open", "Open gripper", "BL0701:Gripper:OpenReq"),
        Command("gripper_close", "Close gripper", "BL0701:Gripper:CloseReq"),
        Command("gate_open", "Open LL gate valve VVR1104", "BL0701:VVR1104:OpenReq"),
        Command("gate_close", "Close LL gate valve VVR1104", "BL0701:VVR1104:CloseReq"),
    )
}

# Read-only EPS flags. None when unreadable; interlocks treat None as "unknown".
FLAGS: dict[str, str] = {
    "gripper_open_cmd": "BL0701:Gripper:OpenCmd",  # commanded, NOT sensed
    "gate_open": "BL0701:VVR1104:IsOpen",
    "gate_closed": "BL0701:VVR1104:IsClosed",
    # Despite the PV name this is the grabber-parked switch: ON with the grabber on its
    # lower stop (Ron, 2026-12-17).
    "grabber_parked": "BL0701:TransferArm:Retracted",
    "ll_vacuum_ok": "BL0701:CCG116:OK",  # OKLL does not exist; OK accepted by Ron 2026-12-17
}


@dataclass(frozen=True)
class SlotHint:
    """Where a slot has been found before: a search start, never a setpoint."""

    hole: int
    face: str
    ll_z: float | None  # most recent value in the current encoder frame
    ll_z_range: tuple[float, float] | None  # spread seen since the 2026-04-08 re-zero
    source: str


# From the "Load lock transfer positions" sheet of the 7.0.1.1 daily alignment log.
# Frames: LL Z and grabber Z were re-zeroed at their lower limits on 2026-04-08 (LL Z
# limit -22.7 -> 0, grabber limit +8.46 -> 0); earlier values are in other frames. The
# gripper and the LL dock were replaced (larger chamfers) on 2026-10-20.
# 2026-12-17/18: the LL Z frame had drifted ~-11.5 mm from the log (hole 1 pin-engaged at
# 120.544; template face_a.hole1 aligns it to ~0.01 mm). Hole 2 was found by eye in the
# slot view (Ron) at 133.144 and confirmed by the first hole-2 insertion (template
# face_a.hole2 taught pin-engaged): pitch 12.60 mm, which the log centres also show
# (132.0 -> 144.6). The ranges below are the log's, in the old frame.
HOLE_PITCH_MM = 12.60
SLOT_HINTS: dict[int, SlotHint] = {
    1: SlotHint(1, "A", 120.544, (128.7, 132.5),
                "pin-engaged 2026-12-17/18 (4 transfers); log range 2026-04..10 is in the "
                "old frame (132.0 on 2026-10-20)"),
    2: SlotHint(2, "A", 133.144, (144.5, 146.6),
                "pin-engaged 2026-12-18 (first insertion, by-eye slot view, Ron); log range "
                "2026-05..10 is in the old frame (144.6 on 2026-10-20)"),
    3: SlotHint(3, "A", 145.744, (157.7, 161.0),
                "pitch estimate from hole 2 (+12.60), BEYOND the 140 ll_z soft limit; log "
                "range 2026-04..07 in the old frame"),
    # Hole 4 sits on face B between holes 1 and 2 along LL Z (Ron, 2026-12-18), so the
    # estimate is hole 1 + half a pitch. The only logged value (139.5, 2024-12/2025-04)
    # is from an older frame and does not convert to anything between holes 1 and 2:
    # find the slot by eye in face B's slot view (ll_rot -90) before the first climb.
    4: SlotHint(4, "B", 126.845, None,
                "pin-engaged 2026-12-18 (first hole-4 insertion; centred by eye in face B's "
                "slot view by Ron = hole 1 + pitch/2); log range 2024-12/2025-04 is in an "
                "older frame (139.0-140.0) and does not convert"),
    # By the same logic hole 5 is probably between holes 2 and 3 (~139.4, just inside the
    # 140 soft limit); never logged, so no hint until it is seen.
    5: SlotHint(5, "B", None, None, "never logged (probably between holes 2 and 3)"),
}

# Dock rotation that points each face's pegs down at the grabber. The 2026-10-20 log
# had face A (holes 1-3) down at -90, but on 2026-12-17 the ll_rot frame was 180 deg
# from that (Ron/Sophie, by eye): face A faces back at 0, UP at -90, toward cam-LL at
# -180 (slot view, taught) and down at -270 (= +90). Face B is 90 deg on: up at 0,
# toward the camera at -90, down at -180. Both down angles are derived from what was
# seen at 0/-90/-180; confirm each by eye on first use. The interlocks only allow the
# grabber to rise out of park at one of these angles (mod 360).
# Pass angles in today's ll_rot frame (2026-12-18 evening, after a Lightfall restart that
# seems to have dropped Ron's -0.43 deg offset of that morning): face A -268.06 (camera
# sweep against face_a.hole2), face B -178.06 (= face A + 90 deg; first hole-4 insertion,
# pin in with no deflection). Readbacks drift with offsets: the parked sweep decides. Note: face B's exchange angle is face A's slot view, so
# at -180 cam-LL looks into face A (pegs in holes 1-3 point at the camera) while face B
# points down at the grabber.
FACE_EXCHANGE_ANGLES: dict[str, float] = {"A": -270.0, "B": -180.0}

# ll_rot backlash (2026-12-17/18, from the dock edge in cam-LL): a reversal of up to ~1.2
# deg barely turns the dock (-267.70 -> -268.98 moved the edge 0.12 px; the sweep slope is
# ~2.2 px/deg). The dock also turns within this play when ll_z travels or an insertion
# pushes it (parked residual +0.10..+0.14 mm, -1.4..-1.6 px). A final ll_rot approach must
# therefore start at least LL_ROT_MIN_OVERTRAVEL_DEG beyond the target on the approach
# side, and a climb must follow a fresh approach, not an old position.
LL_ROT_BACKLASH_DEG = 1.2
LL_ROT_MIN_OVERTRAVEL_DEG = 1.5

# Chamber-side exchange pose from the same sheet, transfers since 2026-04-08 (Ron,
# 2026-12-10: use the log values, so theta is 186-188, not a nominal 180). Search
# starts for the chamber leg, which stays disabled until it is commissioned.
CHAMBER_HINTS: dict[str, dict[str, float | tuple[float, float]]] = {
    "theta": {"value": 188.0, "range": (186.0, 188.0)},  # deg
    "grabber_z": {"value": 531.0, "range": (529.0, 532.5)},  # mm
    "sample_lift": {"value": -1300.0, "range": (-1300.0, -1300.0)},  # µm
    "sample_translate": {"value": 1900.0, "range": (1800.0, 2000.0)},  # µm, typical
}


@dataclass(frozen=True)
class Limits:
    """Geometry and step limits the interlocks enforce."""

    # Grabber at or below this is clear of the LL holder, so the dock may move or
    # rotate, theta may turn, and the gate may close. Park read ~1.60 in the log; in
    # the recordings a held pin was clear of the LL by ~3.7 mm. On 2026-12-17 park (the
    # physical lower limit, LLS=1, TransferArm:Retracted ON) read 3.99, so the
    # grabber_z frame has shifted by ~+2.4 mm; Ron chose to raise this from 3.0 to 4.5
    # (park + 0.5 mm) rather than re-zero. Park re-taught 2026-12-17 at 4.02 (Ron: the
    # lower stop); a move ending there with the parked switch ON counts as reached.
    grabber_clearance_mm: float = 4.5
    # Above this the grabber is near the peg: only fine steps. The alignment log has
    # LL grabs as low as 24.56 mm (a sample sticking out of its screw), so leave margin.
    grabber_approach_mm: float = 23.0
    # 1.0 -> 2.0 mm on 2026-12-17 at Ron's request, after a clean grab and a ~21 mm
    # extraction of hole 1 in 0.2-1 mm steps (dock drag never above ~0.26 mm).
    grabber_fine_step_mm: float = 2.0
    # Slack on every step limit for readback noise: a 1.00005 mm step computed from a
    # 24.35005 readback was refused on 2026-12-17.
    step_slack: float = 0.005
    # LL grabs since the 2026-04-08 re-zero: 24.56-28.0 mm (27.8-28.0 after the
    # 2026-10-20 gripper/dock upgrade). On 2026-12-17 Ron shifted this and
    # grabber_ll_max_mm by +2.4 mm for the grabber_z frame shift (park 1.6 -> 3.99);
    # the offset was only measured at park, so find seating by eye. The approach
    # threshold below was deliberately left at 23.0 (more fine steps, not fewer).
    # Upper end raised 30.9 -> 32.9 with grabber_ll_max_mm (Ron, 2026-12-17) so the
    # gripper can still be operated at the new top.
    gripper_window_mm: tuple[float, float] = (26.9, 32.9)
    # Highest grabber Z that stays in the LL. Above it the grabber enters the chamber,
    # which stays refused until the chamber leg is configured (geometry unknown).
    # 30.9 -> 32.9 on 2026-12-17 (Ron: "expand the grabber z limit 2 mm; we'll try to
    # reach bigger deflection next time"): on the second hole-1 return the seat came at
    # ~30.45 and the dock deflection was still rising at ~0.15 mm/mm at the 30.9 cap.
    grabber_ll_max_mm: float = 32.9
    chamber_enabled: bool = False
    # The grabber may only rise above grabber_clearance_mm with ll_rot within this of a
    # face exchange angle (mod 360); otherwise it climbs into the side/back of the dock.
    # Added 2026-12-17 after ll_rot was found 180 deg off the logged frame (Ron).
    # Widened 1.0 -> 2.5 deg the same day at Ron's request: the grabber only passed
    # hole 1's flange at ll_rot -268.06, 1.94 deg from face A's -270 (the side camera
    # cannot see a rotation error of that size; the operators found it by hand).
    face_exchange_angles: dict[str, float] = field(
        default_factory=lambda: dict(FACE_EXCHANGE_ANGLES))
    exchange_angle_tol_deg: float = 2.5
    # Face changes with a peg possibly held (gripper commanded closed or unreadable): the
    # dock may only turn more than face_hold_tol_deg away from a face exchange angle with
    # LL Z at or below dock_clear_ll_z_mm (the dock's near end ~8 mm from the grabber
    # axis, 2026-12-17), so a 90 deg turn never sweeps the dock's corners past a held pin
    # (tip ~5.8 mm below the underside at park). Rotation sweeps stay within the
    # tolerance. Added 2026-12-18 for hole 4 (face B), the first planned face change with
    # a peg on the grabber.
    # Raised 106.5 -> 108.0 on 2026-12-21 (Ron): turn ll_rot with a sample in the gripper
    # once LL Z has the dock "reasonably out of range of the pin (~108)".
    dock_clear_ll_z_mm: float = 108.0
    face_hold_tol_deg: float = 5.0


# Steps promoted to "one approval per step" on the trust ladder: exchange_propose_sequence
# with approval="per_step" asks once for the whole queue and once for the verdict; each
# move is still interlock-checked on fresh readings, read back and camera-guarded.
# Ron, 2026-12-17, after the hole 1 return: "The long moves that are mostly clear should
# become single approval." (ret_dock_to_hole 8/8 clean, clear_dock 9/9 clean, and he asked
# for ret_retract to go in one go.) dock_to_hole is the load_from_ll twin of
# ret_dock_to_hole. Later the same day, after a second clean hole-1 grab and extraction,
# Ron promoted approach and extract too ("yes, promote both"); use their camera guards
# (extract: per-step deflection limit ~0.4 mm for the slack-taking moves).
# Ron promoted ret_insert after the third clean hole-1 insertion the same day ("yes
# complete the promotion"); guard it with a per-step deflection limit of ~0.18 mm (the
# friction step near 18 mm is +0.13..+0.151) and stop_when seated.
# 2026-12-18, after the first hole-4 (face B) transfer, Ron relaxed the rest: "any that
# still need multiple approvals can be relaxed". Every LL step with motor moves now allows
# one approval per queue (the emergency stop on the Sample Transfer panel was added the
# same evening as the condition for moving toward supervised automatic).
# Every EPS command stays per action (the batch path takes motor moves only).
BATCH_APPROVAL_STEPS: frozenset[str] = frozenset(
    {"precheck", "dock_to_hole", "rotate_to_slot_view", "align_slot", "rotate_to_exchange",
     "check_rotation", "approach", "extract", "clear_dock",
     "ret_precheck", "ret_dock_to_hole", "ret_align", "ret_check_rotation", "ret_insert",
     "ret_retract"})


# Steps whose parked ll_rot calibration sweep runs with one approval and one verdict
# (exchange_rotation_sweep). Ron, 2026-12-17, after the edge reading turned out to depend
# on the direction ll_rot last moved: "we should always do the sweep then ... We should
# have a promoted sweep action that does one approval for a calibration sweep."
SWEEP_STEPS: frozenset[str] = frozenset({"check_rotation", "ret_check_rotation"})


# Supervised runs (2026-12-21, after the live emergency-stop test passed). The operator
# approves a whole run once; inside it the agent's motor queues and rotation sweeps run
# without approval or verdict dialogs, still interlocked, read back, observed and guarded.
# Decisions (Ron, 2026-12-21):
#   1a: trip the emergency stop when the camera itself moved (zoom, camera-offset jump),
#       only pause on the roll check alone (the dock turning within the backlash fakes it);
#   2:  pause only when a sweep's crossing is more than ~1 deg from the proven angle (the
#       springy dock mount shifts the edge level ~1 px between sessions);
#   3:  "just the grip": the only mandatory pause is after the grabber seats on a peg.
# Agreed 2026-12-18 (Ron "agreeed"): trip the emergency stop on a deflection step trip and
# on a readback that misses its target.
SUPERVISED_STEPS: frozenset[str] = BATCH_APPROVAL_STEPS
SUPERVISED_ESTOP_GUARD_KINDS: frozenset[str] = frozenset({"deflection_step", "camera_moved"})
SUPERVISED_SWEEP_TOLERANCE_DEG = 1.0
SUPERVISED_MAX_MINUTES = 120.0
# The camera sees the gripper prongs from about this grabber height up (llcam).
GRIPPER_VISIBLE_MM = 14.8


@dataclass(frozen=True)
class ExchangeConfig:
    axes: dict[str, Axis] = field(default_factory=lambda: dict(AXES))
    commands: dict[str, Command] = field(default_factory=lambda: dict(COMMANDS))
    flags: dict[str, str] = field(default_factory=lambda: dict(FLAGS))
    limits: Limits = field(default_factory=Limits)
    move_timeout_s: float = 120.0
    approval_timeout_s: float = 600.0
    # EPS commands run by hand this session (no write access from tsuru yet): the
    # preflight only warns about them and proposals for them are refused. Opt-in per
    # Lightfall launch via MANUAL_COMMANDS_ENV; empty by default. Added 2026-12-17 (Ron).
    manual_commands: frozenset[str] = frozenset()
    batch_approval_steps: frozenset[str] = BATCH_APPROVAL_STEPS
    sweep_steps: frozenset[str] = SWEEP_STEPS
    supervised_steps: frozenset[str] = SUPERVISED_STEPS
    supervised_estop_guard_kinds: frozenset[str] = SUPERVISED_ESTOP_GUARD_KINDS
    supervised_sweep_tolerance_deg: float = SUPERVISED_SWEEP_TOLERANCE_DEG
    supervised_max_minutes: float = SUPERVISED_MAX_MINUTES
    gripper_visible_mm: float = GRIPPER_VISIBLE_MM


MANUAL_COMMANDS_ENV = "LIGHTFALL_EXCHANGE_MANUAL_COMMANDS"


def manual_commands_from_env(environ=None) -> frozenset[str]:
    """Parse the comma-separated MANUAL_COMMANDS_ENV; unknown names raise."""
    import os
    raw = (os.environ if environ is None else environ).get(MANUAL_COMMANDS_ENV, "")
    names = frozenset(n.strip() for n in raw.split(",") if n.strip())
    unknown = names - set(COMMANDS)
    if unknown:
        raise ValueError(f"{MANUAL_COMMANDS_ENV}: unknown command(s) {sorted(unknown)}")
    return names
