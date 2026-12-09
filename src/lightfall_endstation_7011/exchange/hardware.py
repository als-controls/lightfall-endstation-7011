"""Hardware access for the exchanger: motors, EPS requests and flags.

``ExchangeIO`` is the seam the commissioning session talks to; tests use a fake.
``CatalogIO`` resolves each motor through Lightfall's device catalog (by motor record,
then BCS alias), so moves take the same EPICS path as every other Lightfall move. EPS
requests and flags use the catalog when it knows the PV and plain ophyd signals when not.
All calls block and are meant to run off the Qt main thread, except catalog lookups,
which go through ``call_main``.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from lightfall_endstation_7011.exchange.config import ExchangeConfig
from lightfall_endstation_7011.exchange.interlocks import MachineState


class ExchangeIO(Protocol):
    def snapshot(self) -> MachineState: ...

    def move(self, axis: str, target: float, timeout: float) -> float | None:
        """Move and wait; return the final readback. Stop the axis on timeout."""

    def command(self, key: str) -> None:
        """Write 1 to the command's request PV."""


class HardwareError(RuntimeError):
    pass


def _flag(value: Any) -> bool | None:
    if value is None:
        return None
    try:
        return bool(int(value))
    except (TypeError, ValueError):
        return None


class CatalogIO:
    def __init__(
        self,
        config: ExchangeConfig,
        catalog_getter: Callable[[], Any],
        call_main: Callable[[Callable[[], Any]], Any] = lambda fn: fn(),
        signal_factory: Callable[[str], Any] | None = None,
        read_timeout: float = 2.0,
    ) -> None:
        self.config = config
        self._catalog_getter = catalog_getter
        self._call_main = call_main
        self._signal_factory = signal_factory or _epics_signal
        self._read_timeout = read_timeout
        self._motors: dict[str, Any] = {}
        self._signals: dict[str, Any] = {}

    # --- resolution -------------------------------------------------------------------

    def _lookup(self, *keys: str) -> Any:
        def find():
            catalog = self._catalog_getter()
            if catalog is None or not getattr(catalog, "is_connected", False):
                return None
            for key in keys:
                for getter in ("get_device_by_prefix", "get_device_by_name"):
                    fn = getattr(catalog, getter, None)
                    info = fn(key) if fn else None
                    dev = getattr(info, "ophyd_device", None) if info else None
                    if dev is not None:
                        return dev
            return None

        return self._call_main(find)

    def motor(self, axis: str) -> Any:
        if axis not in self._motors:
            spec = self.config.axes[axis]
            dev = self._lookup(spec.record, spec.bcs)
            if dev is None:
                raise HardwareError(
                    f"{spec.label}: neither {spec.record} nor {spec.bcs} is in the device catalog"
                )
            self._motors[axis] = dev
        return self._motors[axis]

    def signal(self, pv: str) -> Any:
        if pv not in self._signals:
            self._signals[pv] = self._lookup(pv) or self._signal_factory(pv)
        return self._signals[pv]

    # --- reads ------------------------------------------------------------------------

    def snapshot(self) -> MachineState:
        positions: dict[str, float | None] = {}
        moving: dict[str, bool | None] = {}
        soft: dict[str, tuple[float, float] | None] = {}
        for key in self.config.axes:
            try:
                dev = self.motor(key)
            except HardwareError:
                positions[key] = moving[key] = soft[key] = None
                continue
            positions[key] = _position(dev)
            moving[key] = _moving(dev)
            soft[key] = _soft_limits(dev)
        flags = {name: self._read_flag(pv) for name, pv in self.config.flags.items()}
        return MachineState(positions=positions, moving=moving, flags=flags, soft_limits=soft)

    def _read_flag(self, pv: str) -> bool | None:
        try:
            return _flag(self.signal(pv).get(timeout=self._read_timeout))
        except TypeError:
            try:
                return _flag(self.signal(pv).get())
            except Exception:  # noqa: BLE001 - unreadable flag is reported as unknown
                return None
        except Exception:  # noqa: BLE001
            return None

    # --- writes -----------------------------------------------------------------------

    def move(self, axis: str, target: float, timeout: float) -> float | None:
        dev = self.motor(axis)
        status = dev.set(target)
        try:
            status.wait(timeout)
        except Exception as exc:
            try:
                dev.stop()
            finally:
                raise HardwareError(f"{self.config.axes[axis].label}: move failed: {exc}") from exc
        return _position(dev)

    def command(self, key: str) -> None:
        pv = self.config.commands[key].pv
        sig = self.signal(pv)
        try:
            sig.put(1)
        except Exception as exc:
            raise HardwareError(f"writing 1 to {pv} failed: {exc}") from exc


def _position(dev: Any) -> float | None:
    for attr in ("position", "user_readback"):
        val = getattr(dev, attr, None)
        if val is None:
            continue
        try:
            val = val.get() if hasattr(val, "get") else val
            return float(val)
        except Exception:  # noqa: BLE001
            continue
    return None


def _moving(dev: Any) -> bool | None:
    try:
        val = getattr(dev, "moving")
        return bool(val.get() if hasattr(val, "get") else val)
    except Exception:  # noqa: BLE001
        return None


def _soft_limits(dev: Any) -> tuple[float, float] | None:
    try:
        lo = dev.low_limit_travel.get()
        hi = dev.high_limit_travel.get()
        return (float(lo), float(hi))
    except Exception:  # noqa: BLE001
        return None


def _epics_signal(pv: str) -> Any:
    from ophyd.signal import EpicsSignal

    return EpicsSignal(pv, name=pv.replace(":", "_"))
