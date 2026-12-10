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
    "gate_open": "BL0701:VVR1104:isOpen",
    "gate_closed": "BL0701:VVR1104:isClosed",
    "transfer_arm_retracted": "BL0701:TransferArm:Retracted",  # probably the grabber (Ron)
    "ll_vacuum_ok": "BL0701:CCG116:OKLL",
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
SLOT_HINTS: dict[int, SlotHint] = {
    1: SlotHint(1, "A", 132.0, (128.7, 132.5), "19 transfers 2026-04..10; 132.0 on 2026-10-20"),
    2: SlotHint(2, "A", 144.6, (144.5, 146.6), "4 transfers 2026-05..10; 144.6 on 2026-10-20"),
    3: SlotHint(3, "A", 158.7, (157.7, 161.0), "5 transfers 2026-04..07"),
    4: SlotHint(4, "B", 139.5, None, "2024-12/2025-04 only (139.0-140.0), older frame"),
    5: SlotHint(5, "B", None, None, "never logged"),
}

# Dock rotation that points each face's pegs down at the grabber. Face A (holes 1-3):
# -90, "had to reset -86 to -90deg for the 3 holes down position" (2026-10-20). Face B
# (holes 4-5): 90 deg from face A in older logs (-368 vs -98), so about 0 now; confirm.
# At 0 face A also faces cam-LL, which is the slot view seen in the recordings.
FACE_EXCHANGE_ANGLES: dict[str, float] = {"A": -90.0, "B": 0.0}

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
    # rotate, theta may turn, and the gate may close. Park reads ~1.60; in the
    # recordings a held pin was clear of the LL by ~3.7 mm.
    grabber_clearance_mm: float = 3.0
    # Above this the grabber is near the peg: only fine steps. The alignment log has
    # LL grabs as low as 24.56 mm (a sample sticking out of its screw), so leave margin.
    grabber_approach_mm: float = 23.0
    grabber_fine_step_mm: float = 1.0
    # LL grabs since the 2026-04-08 re-zero: 24.56-28.0 mm (27.8-28.0 after the
    # 2026-10-20 gripper/dock upgrade).
    gripper_window_mm: tuple[float, float] = (24.5, 28.5)
    # Highest grabber Z that stays in the LL. Above it the grabber enters the chamber,
    # which stays refused until the chamber leg is configured (geometry unknown).
    grabber_ll_max_mm: float = 28.5
    chamber_enabled: bool = False


@dataclass(frozen=True)
class ExchangeConfig:
    axes: dict[str, Axis] = field(default_factory=lambda: dict(AXES))
    commands: dict[str, Command] = field(default_factory=lambda: dict(COMMANDS))
    flags: dict[str, str] = field(default_factory=lambda: dict(FLAGS))
    limits: Limits = field(default_factory=Limits)
    move_timeout_s: float = 120.0
    approval_timeout_s: float = 600.0
