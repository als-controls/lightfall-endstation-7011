"""Compound analog-input device classes."""

from __future__ import annotations

from ophyd import Component as Cpt
from ophyd import Device
from ophyd.signal import EpicsSignalRO


class UnitsOverrideEpicsSignalRO(EpicsSignalRO):
    """Read-only EPICS signal that reports fixed units instead of the IOC's EGU.

    Use when an IOC record's ``.EGU`` field is wrong and can't be fixed right
    away. The override applies to ``signal.metadata["units"]`` (UI widgets) and
    to ``describe()`` (event descriptors / stored data).

    Parameters
    ----------
    units : str
        Units to report, replacing whatever the IOC sends.
    """

    def __init__(self, *args, units: str, **kwargs):
        self._units_override = units
        super().__init__(*args, **kwargs)
        self._metadata["units"] = units

    def _metadata_changed(self, pvname, cl_metadata, *, from_monitor, update,
                          require_timestamp=False):
        metadata = super()._metadata_changed(
            pvname, cl_metadata, from_monitor=from_monitor, update=update,
            require_timestamp=require_timestamp,
        )
        metadata["units"] = self._units_override
        if update:
            self._metadata["units"] = self._units_override
        return metadata


class BAnalogInputs(Device):
    """Compound device grouping the four B-channel analog inputs.

    Reads four EPICS AI records under a common ``BCS701:`` prefix:

    ===========  ==========================
    Component    PV
    ===========  ==========================
    ``b1``       ``BCS701:B1:ai-AI.VAL``
    ``b2``       ``BCS701:B2:ai-AI.VAL``
    ``b3``       ``BCS701:B3:ai-AI.VAL``
    ``b_tot``    ``BCS701:B_tot:ai-AI.VAL``
    ===========  ==========================

    All four channels are ``hinted`` so they appear in LiveTable and are
    plotted during scans.

    Units are forced to gauss (``G``): as of 2026-10-29 the IOC records' ``.EGU``
    is wrongly set to ``mm``. TODO: once EGU is fixed in the BCS config, switch
    these back to plain ``EpicsSignalRO`` so the IOC is the source of truth.

    Example
    -------
    ::

        ai = BAnalogInputs("BCS701:", name="B_analog_inputs")
        total = ai.b_tot.get()
    """

    b1 = Cpt(UnitsOverrideEpicsSignalRO, "B1:ai-AI.VAL", units="G", kind="hinted")
    b2 = Cpt(UnitsOverrideEpicsSignalRO, "B2:ai-AI.VAL", units="G", kind="hinted")
    b3 = Cpt(UnitsOverrideEpicsSignalRO, "B3:ai-AI.VAL", units="G", kind="hinted")
    b_tot = Cpt(UnitsOverrideEpicsSignalRO, "B_tot:ai-AI.VAL", units="G", kind="hinted")

    _default_read_attrs = ["b1", "b2", "b3", "b_tot"]
