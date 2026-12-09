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
             "BCS701:SampleRotateSteppertheta", "deg", max_step=180.0, tolerance=0.1),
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
class Limits:
    """Geometry and step limits the interlocks enforce."""

    # Grabber at or below this is clear of the LL holder, so the dock may move or
    # rotate, theta may turn, and the gate may close. Park reads ~1.60; in the
    # recordings a held pin was clear of the LL by ~3.7 mm.
    grabber_clearance_mm: float = 3.0
    # Above this the grabber is near the peg: only fine steps.
    grabber_approach_mm: float = 24.0
    grabber_fine_step_mm: float = 1.0
    # LL engagement happened at 27.8-28.0 in the recordings.
    gripper_window_mm: tuple[float, float] = (26.0, 28.5)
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
