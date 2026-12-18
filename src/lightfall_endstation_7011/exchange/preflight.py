"""Pre-run check: is the exchanger reachable, and is anything known to be wrong?

Turns the read-only report from ``ExchangeIO.preflight()`` into **blockers** (no action
may be proposed this session until fixed) and **warnings** (shown to the operator, who
decides). The commissioning session refuses every proposal until a preflight passes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


EPS_GATEWAY = "cagw-bldmz"


@dataclass(frozen=True)
class PreflightResult:
    passed: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    report: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "blockers": list(self.blockers),
                "warnings": list(self.warnings), "report": self.report}


def evaluate(report: dict[str, Any],
             manual_commands: frozenset[str] = frozenset()) -> PreflightResult:
    """``manual_commands``: EPS commands the operator runs by hand this session (e.g. from
    bl701scatter while tsuru has no write access); missing write access to them is a
    warning, not a blocker. Motor axes are never exempt."""
    blockers: list[str] = []
    warnings: list[str] = []

    if not report.get("catalog_connected"):
        blockers.append("Lightfall device catalog is not connected")

    for key, row in report.get("axes", {}).items():
        name = f"{key} ({row.get('record')})"
        if not row.get("resolved"):
            blockers.append(f"{name}: not found in the device catalog ({row.get('error', '')})")
            continue
        if row.get("position") is None:
            blockers.append(f"{name}: position unreadable")
        if row.get("write_access") is False:
            blockers.append(f"{name}: no write access (caproxy lease or CA security?)")
        elif row.get("write_access") is None:
            warnings.append(f"{name}: write access not reported; the first move will tell")
        if row.get("soft_limits") is None:
            warnings.append(f"{name}: soft limits unreadable; limit checks are off for it")

    for key, row in report.get("commands", {}).items():
        if key in manual_commands:
            if row.get("write_access") is not True:
                warnings.append(f"{key} ({row.get('pv')}): no write access; done by hand "
                                "this session (manual command), proposals for it are refused")
            continue
        if row.get("write_access") is False:
            blockers.append(f"{key} ({row.get('pv')}): no write access")
        elif row.get("write_access") is None:
            warnings.append(f"{key} ({row.get('pv')}): write access not reported")

    flags = report.get("flags", {})
    unreadable = [k for k, row in flags.items() if row.get("value") is None]
    if {"gate_open", "gate_closed"} <= set(unreadable):
        warnings.append(
            "VVR1104 status PVs both unreadable: check the spelling (:isOpen/:isClosed vs "
            ":IsOpen/:IsClosed as on other valves in the EPS screen)"
        )
        unreadable = [k for k in unreadable if k not in ("gate_open", "gate_closed")]
    for key in unreadable:
        warnings.append(f"EPS flag {key} ({flags[key].get('pv')}) unreadable")

    # 2026-12-17: the BL0701 EPS PVs only answer through the cagw-bldmz gateway, and a
    # Lightfall started from a terminal opened before ~/.bashrc gained it had none.
    addr = report.get("ca_addr_list")
    any_flag_unreadable = any(row.get("value") is None for row in flags.values())
    if any_flag_unreadable and addr is not None and EPS_GATEWAY not in addr:
        warnings.append(
            f"this Lightfall process has EPICS_CA_ADDR_LIST={addr!r}, without {EPS_GATEWAY}: "
            "the EPS flags answer only through that gateway. Restart Lightfall from the "
            "desktop launcher or a NEW terminal (~/.bashrc sets it).")

    return PreflightResult(not blockers, tuple(blockers), tuple(warnings), report)
