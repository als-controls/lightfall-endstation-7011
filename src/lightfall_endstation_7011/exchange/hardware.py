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
from lightfall_endstation_7011.exchange.estop import ESTOP, EmergencyStop, stop_device
from lightfall_endstation_7011.exchange.interlocks import MachineState


class ExchangeIO(Protocol):
    def snapshot(self) -> MachineState: ...

    def move(self, axis: str, target: float, timeout: float) -> float | None:
        """Move and wait; return the final readback. Stop the axis on timeout."""

    def command(self, key: str) -> None:
        """Write 1 to the command's request PV."""

    def preflight(self) -> dict[str, Any]:
        """Read-only connectivity report: see :meth:`CatalogIO.preflight`."""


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
        estop: EmergencyStop | None = None,
    ) -> None:
        self.config = config
        self._catalog_getter = catalog_getter
        self._call_main = call_main
        self._signal_factory = signal_factory or _epics_signal
        self._read_timeout = read_timeout
        self._motors: dict[str, Any] = {}
        self._signals: dict[str, Any] = {}
        # Flag PVs that failed to connect. Every snapshot reads every flag, and an
        # unreachable PV costs the full connection timeout (1-2 s each, ~5 s per snapshot
        # and 3 snapshots per action on 2026-12-17, when Lightfall had been started without
        # the cagw-bldmz gateway). Once a PV has failed, later reads return "unknown" at
        # once while its channel is still unconnected; the channel keeps connecting in the
        # background and is used as soon as it comes up. preflight() retries them all.
        self._dead: set[str] = set()
        # The emergency stop sends a stop to every axis resolved so far (all five after
        # the first snapshot) and refuses new moves until the operator resets it.
        self.estop = estop or ESTOP
        self.estop.register_stopper("exchange_axes", self.stop_all)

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
            sig = self.signal(pv)
        except Exception:  # noqa: BLE001 - unreadable flag is reported as unknown
            self._dead.add(pv)
            return None
        if pv in self._dead and getattr(sig, "connected", None) is False:
            return None
        try:
            value = _flag(sig.get(timeout=self._read_timeout))
        except TypeError:
            try:
                value = _flag(sig.get())
            except Exception:  # noqa: BLE001
                self._dead.add(pv)
                return None
        except Exception:  # noqa: BLE001
            self._dead.add(pv)
            return None
        self._dead.discard(pv)
        return value

    def preflight(self) -> dict[str, Any]:
        """Check, without writing anything, that the exchanger is reachable.

        Per axis: found in the catalog, position and soft limits readable, setpoint
        write access (when the client library reports it). Per EPS flag: readable. Per
        command: request PV write access. ``write_access`` None means "not reported";
        the first approved action is then the real test.
        """
        self._dead.clear()  # retry every flag with the full timeout
        axes: dict[str, dict[str, Any]] = {}
        for key, spec in self.config.axes.items():
            row: dict[str, Any] = {"record": spec.record, "bcs": spec.bcs}
            try:
                dev = self.motor(key)
            except HardwareError as exc:
                row.update(resolved=False, error=str(exc))
                axes[key] = row
                continue
            row.update(
                resolved=True,
                position=_position(dev),
                soft_limits=_soft_limits(dev),
                write_access=_write_access(getattr(dev, "user_setpoint", dev),
                                           self._read_timeout),
            )
            axes[key] = row
        flags = {
            name: {"pv": pv, "value": self._read_flag(pv)}
            for name, pv in self.config.flags.items()
        }
        commands = {}
        for key, cmd in self.config.commands.items():
            try:
                access = _write_access(self.signal(cmd.pv), self._read_timeout)
            except Exception:  # noqa: BLE001
                access = None
            commands[key] = {"pv": cmd.pv, "write_access": access}
        catalog = self._call_main(self._catalog_getter)
        import os  # noqa: PLC0415
        return {
            "ca_addr_list": os.environ.get("EPICS_CA_ADDR_LIST"),
            "catalog_connected": bool(getattr(catalog, "is_connected", False)),
            "axes": axes,
            "flags": flags,
            "commands": commands,
        }

    # --- writes -----------------------------------------------------------------------

    def move(self, axis: str, target: float, timeout: float) -> float | None:
        label = self.config.axes[axis].label
        try:
            self.estop.check()
        except Exception as exc:
            raise HardwareError(f"{label}: not moved: {exc}") from exc
        dev = self.motor(axis)
        status = dev.set(target)
        try:
            status.wait(timeout)
        except Exception as exc:
            try:
                dev.stop()
            finally:
                if self.estop.tripped:
                    raise HardwareError(f"{label}: stopped by the emergency stop") from exc
                raise HardwareError(f"{label}: move failed: {exc}") from exc
        if self.estop.tripped:  # the stop may complete the status without an error
            raise HardwareError(f"{label}: stopped by the emergency stop at "
                                f"{_position(dev)}")
        return _position(dev)

    def stop_all(self) -> None:
        """Send a stop to every resolved axis without waiting (emergency stop)."""
        errors = []
        for axis, dev in list(self._motors.items()):
            try:
                stop_device(dev)
            except Exception as exc:  # noqa: BLE001 - stop the others regardless
                errors.append(f"{axis}: {exc}")
        if errors:
            raise HardwareError("; ".join(errors))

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


def _write_access(sig: Any, timeout: float = 2.0) -> bool | None:
    """CA write access, read only once the channel is connected.

    An unconnected ophyd ``EpicsSignal`` (caproto layer) reports ``write_access=True``
    by default, so reading it before the connection completes reports a read-only
    channel as writable (2026-12-17: the EPS request PVs, served read-only by the
    cagw-bldmz gateway, passed preflight and then refused gripper_close). Unconnected
    or unknown -> None ("not reported").
    """
    wait = getattr(sig, "wait_for_connection", None)
    if wait is not None:
        try:
            wait(timeout=timeout)
        except Exception:  # noqa: BLE001 - not connected: access unknown
            return None
    if getattr(sig, "connected", True) is False:
        return None
    try:
        val = getattr(sig, "write_access")
    except Exception:  # noqa: BLE001
        return None
    return val if isinstance(val, bool) else None


def _epics_signal(pv: str) -> Any:
    from ophyd.signal import EpicsSignal

    return EpicsSignal(pv, name=pv.replace(":", "_"))
