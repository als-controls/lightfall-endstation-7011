from lightfall_endstation_7011.exchange.preflight import evaluate

from .fakes import healthy_preflight


def test_healthy_report_passes_cleanly():
    result = evaluate(healthy_preflight())
    assert result.passed and not result.blockers and not result.warnings


def test_missing_axis_and_unreadable_position_block():
    report = healthy_preflight()
    report["axes"]["ll_z"] = {"record": "BL701:acr01:m3", "resolved": False, "error": "nope"}
    report["axes"]["theta"]["position"] = None
    result = evaluate(report)
    assert not result.passed
    assert any("ll_z" in b for b in result.blockers)
    assert any("theta" in b and "unreadable" in b for b in result.blockers)


def test_no_write_access_blocks_unknown_warns():
    report = healthy_preflight()
    report["axes"]["grabber_z"]["write_access"] = False
    report["commands"]["gripper_close"]["write_access"] = None
    result = evaluate(report)
    assert any("grabber_z" in b for b in result.blockers)
    assert any("gripper_close" in w for w in result.warnings)


def test_vvr1104_spelling_hint():
    report = healthy_preflight()
    report["flags"]["gate_open"]["value"] = None
    report["flags"]["gate_closed"]["value"] = None
    result = evaluate(report)
    assert result.passed
    assert any(":IsOpen" in w for w in result.warnings)
    assert not any(w.startswith("EPS flag gate_") for w in result.warnings)


def test_unreadable_soft_limits_warn():
    report = healthy_preflight()
    report["axes"]["ll_rot"]["soft_limits"] = None
    result = evaluate(report)
    assert result.passed and any("soft limits" in w for w in result.warnings)


def test_manual_commands_warn_instead_of_block():
    report = healthy_preflight()
    for key in report["commands"]:
        report["commands"][key]["write_access"] = False
    report["axes"]["ll_z"]["write_access"] = False
    manual = frozenset(report["commands"])
    result = evaluate(report, manual)
    # only the axis blocks; motors are never exempt
    assert [b for b in result.blockers] and all("ll_z" in b for b in result.blockers)
    assert all(any(k in w and "by hand" in w for w in result.warnings) for k in manual)
    report["axes"]["ll_z"]["write_access"] = True
    assert evaluate(report, manual).passed
    assert not evaluate(report).passed


def test_manual_commands_from_env():
    import pytest
    from lightfall_endstation_7011.exchange.config import (
        MANUAL_COMMANDS_ENV, manual_commands_from_env)
    assert manual_commands_from_env({}) == frozenset()
    env = {MANUAL_COMMANDS_ENV: "gripper_open, gripper_close,gate_open,gate_close"}
    assert manual_commands_from_env(env) == {"gripper_open", "gripper_close",
                                             "gate_open", "gate_close"}
    with pytest.raises(ValueError):
        manual_commands_from_env({MANUAL_COMMANDS_ENV: "gripper_opn"})


def test_missing_eps_gateway_is_named_when_flags_are_unreadable():
    from lightfall_endstation_7011.exchange.preflight import evaluate

    from .fakes import healthy_preflight

    report = healthy_preflight()
    report["ca_addr_list"] = "192.168.10.255 131.243.73.255"
    for row in report["flags"].values():
        row["value"] = None
    out = evaluate(report)
    assert any("cagw-bldmz" in w and "NEW terminal" in w for w in out.warnings)
    report["ca_addr_list"] += " cagw-bldmz.als.lbl.gov"
    assert not any("NEW terminal" in w for w in evaluate(report).warnings)
