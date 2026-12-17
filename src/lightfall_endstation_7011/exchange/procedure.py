"""The exchange procedure as data, for the commissioning skill.

Each step says what it is for, what to do, what the cameras should show afterwards
(so Sophie can confirm or correct it), and what it would take to automate it. The
"automation" note is the point of commissioning: every approved, confirmed run of a
step is evidence for that note.

Slot alignment (Ron, 2026-12-08): rotate the dock to a view of the slots, align the
slot visually, then rotate back to the exchange orientation.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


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
        "rotate_to_slot_view", "ll", "Rotate the dock to the slot view",
        "Show the slots face-on to cam-LL so the target slot can be lined up by eye.",
        ("ll_rot -> slot-view angle for the target slot's face (face A: -180°, taught 2026-12-17)",),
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
        ("ll_rot -> exchange angle for this face (face A ≈-270°, face B ≈-180° as of 2026-12-17; confirm by eye)",),
        "Peg flange hanging below the holder, centred over the grabber.",
        "Single move; verify rotation returned (alignment template in the exchange view).",
    ),
    Step(
        "approach", "ll", "Raise the grabber to the peg",
        "Bring the prongs around the flange without pushing the dock too far.",
        ("grabber_rot to the sample's chamber orientation, chosen by the operator (set "
         "while parked; it is carried unchanged to the chamber)",
         "grabber_z -> 23 mm (fast)",
         "grabber_z up in ≤2 mm steps to the grab height (hole 1: 30.35 on 2026-12-17)"),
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

PROCEDURES: dict[str, tuple[Step, ...]] = {"load_from_ll": LOAD_FROM_LL}


def get_step(procedure: str, step_id: str) -> Step | None:
    return next((s for s in PROCEDURES.get(procedure, ()) if s.id == step_id), None)
