"""The exchange procedure as data, for the commissioning skill.

Each step says what it is for, what to do, what the cameras should show afterwards
(so Sophie can confirm or correct it), and what it would take to automate it. The
"automation" note is the point of commissioning: every approved, confirmed run of a
step is evidence for that note.

Slot alignment (Ron, 2026-12-08): rotate the dock to a view of the slots, align the
slot visually, then rotate back to the exchange orientation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace


@dataclass(frozen=True)
class Step:
    id: str
    leg: str  # "ll" or "chamber"
    title: str
    purpose: str
    actions: tuple[str, ...]
    expect: str
    automation: str
    enabled: bool = True

    def as_dict(self) -> dict:
        return asdict(self)


# Rotation check, in both procedures (return_to_ll's copy is ret_check_rotation).
# Added 2026-12-17 for the next run, where the operator deliberately offsets ll_rot: the
# grabber only passed hole 1's flange at ll_rot -268.06, and a ~1 deg error collided. The
# side camera cannot see the peg tilt along its line of sight, but the dock's lit
# underside edge moves with rotation (848.05 px at -270, 846.97 at -269.05, ~843.0 at
# -268.06, camera fixed to 0.25 px), so the edge height against a reference taught at the
# known-good angle is a rotation reading (exchange_observe: rotation).
CHECK_ROTATION = Step(
    "check_rotation", "ll", "Check the dock rotation from the image",
    "ll_rot readbacks can be offset; the peg must point straight down at the grabber.",
    ("grabber parked, dock over the axis at the face exchange angle",
     "ALWAYS a parked calibration sweep (exchange_rotation_sweep, one approval): "
     "overtravel ≥1.5 deg (the ll_rot backlash is ~1.2 deg), then 0.5 deg steps over "
     "~±1.5 deg, every point approached from the same side, settled image at each (Ron, "
     "2026-12-17: the edge reading depends on the direction ll_rot last moved); dy is "
     "against the rotation reference of THIS hole (per-hole references; the edge is not "
     "parallel to the LL Z travel)",
     "end at the angle with finish_at (\"crossing\", or the angle proven for this hole), "
     "which approaches it from the sweep's side with ≥1.5 deg overtravel; never a single "
     "0.5 deg overtravel by hand (2026-12-18: that left the dock 0.6 deg short)",
     "the climb must follow this approach directly: long ll_z moves and insertion pushes "
     "turn the dock within the backlash",
     "face B (hole 4): at -180 cam-LL sees face A's plate edge (≈853 px); its curve is "
     "linear (≈-1.9 px/deg, ROTATION_CURVES face_b) with no feature at the pass angle, so "
     "sweep and finish at the proven angle (-178.06 on 2026-12-18) against the "
     "face_b.hole4 reference (852.88 px); for hole 5 go to hole 4's angle and teach "
     "face_b.hole5 once the grabber has passed its flange"),
    "Dock edge at the target height when approached from the sweep's side; the operator "
    "agrees the peg points straight down (ideally from a second view).",
    "Camera-only once the edge-vs-angle curve is calibrated over the offsets in use; "
    "evidence from this step decides whether a rotation error can be found without a "
    "collision.",
)

LOAD_FROM_LL: tuple[Step, ...] = (
    Step(
        "precheck", "ll", "Check the starting state",
        "Know where everything is before anything moves.",
        ("read status: all axes, gripper command, VVR1104, grabber parked switch, LL vacuum",),
        "Grabber parked (lower stop, about 4.0 mm, parked switch ON), gripper open, no peg on "
        "the grabber.",
        "Fully automatable: read-only checks with fixed pass conditions.",
    ),
    Step(
        "dock_to_hole", "ll", "Bring the dock over the grabber",
        "Move the dock from the clear position to near the target hole, grabber parked.",
        ("ll_z from the clear position toward the hole hint (hole 1: 120.544, hole 2: "
         "133.144 on 2026-12-18; pitch 12.60 mm; hole 4, face B: 126.845, pin-engaged "
         "2026-12-18; the face_b.hole4 template aligns it from the camera), "
         "≤15 mm moves (one approval per queue: approval=\"per_step\")",
         "a face change (e.g. face A -> face B for hole 4) happens at the clear position "
         "BEFORE this move when a peg may be on the grabber (interlock), never over the "
         "axis"),
        "Dock over the grabber axis; nothing touches (grabber parked).",
        "Long, clear moves under the interlocks; promoted to one approval per step "
        "(Ron, 2026-12-17).",
    ),
    Step(
        "rotate_to_slot_view", "ll", "Rotate the dock to the slot view",
        "Show the slots face-on to cam-LL so the target slot can be lined up by eye.",
        ("ll_rot -> slot-view angle for the target slot's face (face A: -180°, taught "
         "2026-12-17; face B: -88.487, taught 2026-12-18 with that day's offset: face A then "
         "points UP, so check any peg in holes 1-3 clears)",
         "≤95° per move: from face A's exchange angle to -90 is two moves"),
        "cam-LL looks into the slot face; the target slot and its neighbours are visible.",
        "Needs taught slot-view angles per face; then a single move plus a vision check "
        "that the face is the expected one.",
    ),
    Step(
        "align_slot", "ll", "Line the slot up with the grabber axis",
        "Correct LL Z, which does not reproduce, from the image instead of the encoder.",
        ("ll_z to the slot hint, then small moves until the slot sits on the taught "
         "grabber-axis mark (hints have scattered by up to 4 mm, about a third of the pitch)",),
        "Target slot centred on the grabber-axis mark; Sophie confirms each correction.",
        "Visual servoing against a taught slot template (exchange.vision.alignment); "
        "needs a template per slot taught here, in the slot view.",
    ),
    Step(
        "rotate_to_exchange", "ll", "Rotate back to the exchange orientation",
        "Point the slot's peg down at the grabber.",
        ("ll_rot -> exchange angle for this face (2026-12-18 evening frame: face A -268.06, "
         "face B -178.06, 90° apart; the morning's -268.485 was lost with a restart, so "
         "readbacks are hints: the rotation check sweep decides)",),
        "Peg flange hanging below the holder, centred over the grabber.",
        "Single move; verify rotation returned (alignment template in the exchange view).",
    ),
    CHECK_ROTATION,
    Step(
        "approach", "ll", "Raise the grabber to the peg",
        "Bring the prongs around the flange without pushing the dock too far.",
        ("grabber_rot: leave it where it is unless the operator asks for a change (Ron, "
         "2026-12-18: assume the current rotation is fine; do not ask). Set it only while "
         "parked; it is carried unchanged to the chamber",
         "grabber_z -> 23 mm (fast)",
         "grabber_z up in ≤2 mm steps as a guarded queue with stop_when seated; the seat "
         "is where the camera says seated, NOT a fixed height (30.35 on 2026-12-17, 30.00 "
         "at holes 1 and 2 on 2026-12-18; going on to 30.35 then pushed the dock +0.30 mm)"),
        "Prongs straddle the flange; the dock lifts slightly on contact (about 0.1 mm).",
        "Deflection tracking gives contact and seating (exchange.vision.deflection); "
        "needs the cam-LL deflection ROI and limits agreed here.",
    ),
    Step(
        "grip", "ll", "Close the gripper",
        "Hold the peg.",
        ("gripper_close",),
        "The collar appears around the grabber (gripper detector reads CLOSED).",
        "One command plus the gripper detector at grab height.",
    ),
    Step(
        "extract", "ll", "Pull the peg out of the holder",
        "Withdraw the pin without dragging the dock down too far.",
        ("grabber_z down in ≤2 mm steps until the pin clears the dock (≈1 mm of grip slack, "
         "then ≈21 mm of pin: clear by ≈9 mm on 2026-12-17)",
         "grabber_z -> park (the lower stop, about 4.0 mm)"),
        "The pin slides out; the dock dips while it slides (0.14-0.26 mm on 2026-12-17) and "
        "recovers.",
        "Deflection limits stop a stuck pin; peg-on-grabber check at park.",
    ),
    Step(
        "clear_dock", "ll", "Move the dock out of the grabber's path",
        "Open the way up into the chamber.",
        ("ll_z -> clear position (taught 2026-12-17: 6.0, 1 mm inside the 5.0 soft limit; "
         "the dock must be well out of the grabber arm's path up to the chamber, not just "
         "off the pin)",),
        "Nothing above the grabber in cam-LL.",
        "Single move to a taught position; the image check that the path is empty.",
    ),
    Step(
        "open_gate", "chamber", "Open VVR1104",
        "Required before the grabber enters the chamber (Ron).",
        ("gate_open", "confirm VVR1104:IsOpen"),
        "Valve reads open on the EPS screen.",
        "One command plus the IsOpen readback.",
        enabled=False,
    ),
    Step(
        "chamber_transfer", "chamber", "Insert into the chamber receptacle",
        "Theta to the exchange angle (CHAMBER_HINTS: 186-188° from the log, Ron: use the log "
        "values), Sample Lift -1300 µm and Sample Translate ~1800-2000 µm, grabber up to "
        "~529-532 mm, insert, "
        "release, retract, close the gate, theta back to 0°. Empty-gripper entry trick from "
        "the log: close the gripper with translate at 2000, open after going up slightly, "
        "then return translate to 1800.",
        ("disabled until the chamber geometry and cam-chamber footage are in",),
        "To be written once cam-chamber footage exists.",
        "Same pattern as the LL leg, with cam-chamber.",
        enabled=False,
    ),
)

# Putting a peg held on the parked grabber back into a dock hole: the LL leg of
# load_from_ll in reverse, first run planned for 2026-12-17 (hole 1, face A). Every
# step names the camera reading (exchange_observe / the queue guard) that guides it.
RETURN_TO_LL: tuple[Step, ...] = (
    Step(
        "ret_precheck", "ll", "Check the starting state",
        "Peg on the parked grabber, gripper commanded closed, dock clear.",
        ("read status", "exchange_observe: gripper not visible at park; dock not over axis"),
        "Grabber parked (lower stop, ~4.0 mm) holding the peg; dock out of the way.",
        "Read-only checks with fixed pass conditions.",
    ),
    Step(
        "ret_dock_to_hole", "ll", "Bring the dock back over the grabber",
        "Put the target hole above the peg with the grabber parked.",
        ("ll_z from the clear position toward the hole (hole 1: 120.544, hole 2: 133.144 "
         "on 2026-12-18; hole 4: 126.845), ≤15 mm moves; change face (if the "
         "target is on the other face) at the clear position first, the interlocks refuse "
         "it over the axis with the gripper closed; ll_rot stays at the face's exchange angle (face A "
         "-268.06, face B -178.06 in the 2026-12-18 evening frame), but the ll_z travel can turn "
         "the dock within the backlash: the rotation check re-approaches it",
         "exchange_observe set_baseline=true once there (grabber parked): the deflection "
         "reference for this pose"),
        "Dock over the axis; the pin tip ~5.8 mm below the dock underside.",
        "Taught moves plus the dock-over-axis check; the baseline is automatic.",
    ),
    replace(CHECK_ROTATION, id="ret_check_rotation"),
    Step(
        "ret_align", "ll", "Line the hole up with the pin",
        "LL Z does not reproduce: correct it from the image, not the encoder.",
        ("exchange_observe: align[<template>].correction_mm, trusted",
         "ll_z by the correction until |correction| < 0.02 mm (re-observe after each)"),
        "Hole template offset within 0.02 mm; the operator agrees the pin is under the hole.",
        "Fully camera-guided once templates exist per hole: the template is taught while "
        "that hole's pin is engaged on the grabber (aligned by definition).",
    ),
    Step(
        "ret_insert", "ll", "Push the pin into the hole",
        "Seat the peg without bending the dock.",
        ("grabber_z up to ~8.5 mm (pin tip still below the dock)",
         "then ≤2 mm steps (smaller near the end) as a guarded queue: "
         "max_deflection_mm, max_deflection_step_mm; watch peg.pin_out_mm fall to 0",
         "the friction plateau varies between runs (+0.23 to +0.38 mm on 2026-12-17/18): "
         "allow max_deflection_mm ~0.5 until seated, then seat-push in 0.05 mm steps with "
         "max_deflection_mm ≈ plateau + 0.05"),
        "The pin slides in (dock lifts slightly while it does); the flange ends against the "
        "washer stack (pin_out_mm ≈ 0).",
        "Guarded queue: deflection limits stop a jam; pin_out_mm gives progress and seating. "
        "Promoted to one approval per step (Ron, 2026-12-17).",
    ),
    Step(
        "ret_release", "ll", "Open the gripper",
        "Leave the peg in the dock.",
        ("gripper_open (EPS; from bl701scatter until tsuru has write access)",
         "exchange_observe: gripper state open"),
        "Prongs move out ~0.5 mm (camera: prong x back to the open position).",
        "One command plus the camera's prong-position gripper state.",
    ),
    Step(
        "ret_retract", "ll", "Lower the empty grabber to park",
        "Withdraw without pulling the peg back out.",
        ("grabber_z down in ≤2 mm steps until ~23 mm (guard: pin_out_mm stays 0, dock "
         "returns to its baseline)", "then grabber_z -> park (the lower stop)"),
        "The peg stays in the dock; the dock settles back to its baseline.",
        "Guarded queue; the peg-stayed check is pin_out_mm and the flange rim.",
    ),
)

PROCEDURES: dict[str, tuple[Step, ...]] = {
    "load_from_ll": LOAD_FROM_LL,
    "return_to_ll": RETURN_TO_LL,
}


def get_step(procedure: str, step_id: str) -> Step | None:
    """Find a step in ``procedure``, or in any procedure (step ids are unique)."""
    found = next((s for s in PROCEDURES.get(procedure, ()) if s.id == step_id), None)
    if found is None:
        found = next((s for steps in PROCEDURES.values() for s in steps if s.id == step_id),
                     None)
    return found
