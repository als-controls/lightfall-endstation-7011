import pytest

from lightfall_endstation_7011.exchange.config import ExchangeConfig
from lightfall_endstation_7011.exchange.hardware import CatalogIO, HardwareError


class _Sig:
    def __init__(self, value=0.0, fail=False):
        self.value, self.fail, self.puts = value, fail, []

    def get(self, timeout=None):
        if self.fail:
            raise TimeoutError("not connected")
        return self.value

    def put(self, v):
        self.puts.append(v)


class _Status:
    def __init__(self, fail):
        self.fail = fail

    def wait(self, timeout):
        if self.fail:
            raise TimeoutError("took too long")


class _Motor:
    def __init__(self, pos, fail=False):
        self.position, self.fail, self.stopped = pos, fail, False
        self.moving = False
        self.low_limit_travel, self.high_limit_travel = _Sig(0.0), _Sig(200.0)

    def set(self, target):
        if not self.fail:
            self.position = target
        return _Status(self.fail)

    def stop(self):
        self.stopped = True


class _Info:
    def __init__(self, dev):
        self.ophyd_device = dev


class _Catalog:
    is_connected = True

    def __init__(self, by_prefix=None, by_name=None):
        self.by_prefix, self.by_name = by_prefix or {}, by_name or {}

    def get_device_by_prefix(self, p):
        return self.by_prefix.get(p)

    def get_device_by_name(self, n):
        return self.by_name.get(n)


def _io(catalog, signals=None):
    signals = signals if signals is not None else {}
    return CatalogIO(ExchangeConfig(), lambda: catalog,
                     signal_factory=lambda pv: signals.setdefault(pv, _Sig(1)))


def test_motor_resolved_by_record_then_bcs_alias():
    m3, m6 = _Motor(144.6), _Motor(1.6)
    cat = _Catalog(by_prefix={"BL701:acr01:m3": _Info(m3)},
                   by_name={"BCS701:SampleVerticalTranslate": _Info(m6)})
    io = _io(cat)
    assert io.motor("ll_z") is m3
    assert io.motor("grabber_z") is m6
    with pytest.raises(HardwareError):
        io.motor("theta")


def test_snapshot_marks_missing_axes_unreadable():
    cat = _Catalog(by_prefix={"BL701:acr01:m6": _Info(_Motor(1.6))})
    state = _io(cat).snapshot()
    assert state.positions["grabber_z"] == 1.6
    assert state.soft_limits["grabber_z"] == (0.0, 200.0)
    assert state.positions["ll_z"] is None
    assert state.flags["gate_open"] is True


def test_unreadable_flag_is_none():
    signals = {"BL0701:VVR1104:IsOpen": _Sig(fail=True)}
    state = _io(_Catalog(), signals).snapshot()
    assert state.flags["gate_open"] is None


def test_move_and_timeout_stops_axis():
    ok, stuck = _Motor(144.6), _Motor(1.6, fail=True)
    cat = _Catalog(by_prefix={"BL701:acr01:m3": _Info(ok), "BL701:acr01:m6": _Info(stuck)})
    io = _io(cat)
    assert io.move("ll_z", 144.0, 5) == 144.0
    with pytest.raises(HardwareError):
        io.move("grabber_z", 5.0, 5)
    assert stuck.stopped


def test_preflight_report():
    m6 = _Motor(1.6)
    m6.user_setpoint = type("SP", (), {"write_access": True})()
    cat = _Catalog(by_prefix={"BL701:acr01:m6": _Info(m6)})
    report = _io(cat).preflight()
    assert report["catalog_connected"] is True
    assert report["axes"]["grabber_z"]["resolved"] is True
    assert report["axes"]["grabber_z"]["write_access"] is True
    assert report["axes"]["ll_z"]["resolved"] is False
    assert report["commands"]["gate_open"]["write_access"] is None
    assert report["flags"]["ll_vacuum_ok"]["value"] is True


def test_command_writes_one():
    signals = {}
    io = _io(_Catalog(), signals)
    io.command("gripper_close")
    assert signals["BL0701:Gripper:CloseReq"].puts == [1]


class _AccessSig:
    def __init__(self, write, connected=True, connect_error=False):
        self.write_access, self.connected, self._err = write, connected, connect_error

    def wait_for_connection(self, timeout=None):
        if self._err:
            raise TimeoutError("not connected")


@pytest.mark.parametrize("sig,expected", [
    (_AccessSig(True), True),
    (_AccessSig(False), False),
    # caproto ophyd reports write_access=True before connecting: never trust that
    (_AccessSig(True, connected=False), None),
    (_AccessSig(True, connect_error=True), None),
])
def test_write_access_only_counts_once_connected(sig, expected):
    from lightfall_endstation_7011.exchange.hardware import _write_access

    assert _write_access(sig, timeout=0.1) is expected


class _DeadSig:
    """An EPS flag that never connects: every get() costs the full timeout."""

    connected = False

    def __init__(self):
        self.gets = 0

    def get(self, timeout=None):
        self.gets += 1
        raise TimeoutError("not connected")


def test_dead_flags_are_not_waited_on_every_snapshot():
    dead = _DeadSig()
    cfg = ExchangeConfig()
    io = CatalogIO(cfg, lambda: _Catalog(), signal_factory=lambda pv: dead)
    first = io.snapshot()
    assert all(v is None for v in first.flags.values())
    n = dead.gets
    assert n == len(cfg.flags)
    io.snapshot()
    io.snapshot()
    assert dead.gets == n  # later snapshots return "unknown" at once
    dead.connected = True  # channel came up: read again
    io.snapshot()
    assert dead.gets == 2 * n


def test_preflight_retries_dead_flags_and_reports_the_address_list(monkeypatch):
    monkeypatch.setenv("EPICS_CA_ADDR_LIST", "192.168.10.255")
    dead = _DeadSig()
    cfg = ExchangeConfig()
    io = CatalogIO(cfg, lambda: _Catalog(), signal_factory=lambda pv: dead)
    io.snapshot()
    n = dead.gets
    report = io.preflight()
    assert dead.gets >= 2 * n
    assert report["ca_addr_list"] == "192.168.10.255"
