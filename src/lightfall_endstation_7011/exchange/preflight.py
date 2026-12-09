"""Pre-run check: is the exchanger reachable, and is anything known to be wrong?

Turns the read-only report from ``ExchangeIO.preflight()`` into **blockers** (no action
may be proposed this session until fixed) and **warnings** (shown to the operator, who
decides). The commissioning session refuses every proposal until a preflight passes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PreflightResult:
    passed: bool
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    report: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {"passed": self.passed, "blockers": list(self.blockers),
                "warnings": list(self.warnings), "report": self.report}


def evaluate(report: dict[str, Any]) -> PreflightResult:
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

    return PreflightResult(not blockers, tuple(blockers), tuple(warnings), report)
