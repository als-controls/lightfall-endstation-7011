from lightfall_endstation_7011.exchange.journal import PROMOTION_STREAK, Journal, trust_report


def _move(step, decision="approved", outcome="ok", **kw):
    return {"kind": "move", "step": step, "decision": decision, "outcome": outcome, **kw}


def test_streak_and_promotion():
    entries = [_move("grip") for _ in range(PROMOTION_STREAK)]
    report = trust_report(entries)["steps"]["grip"]
    assert report["outcome_ok"] == PROMOTION_STREAK
    assert report["promotion_candidate"]


def test_corrections_reset_the_streak():
    entries = [_move("approach")] * 4 + [_move("approach", outcome="not_ok",
                                              outcome_feedback="dock lifted too far")]
    report = trust_report(entries)["steps"]["approach"]
    assert report["streak"] == 0 and not report["promotion_candidate"]
    assert "dock lifted too far" in report["feedback"]


def test_refusals_rejections_failures_counted():
    entries = [
        _move("align_slot", decision="refused", outcome=None),
        _move("align_slot", decision="rejected", outcome=None, feedback="wrong slot"),
        _move("align_slot", error="following error"),
        {"kind": "remark", "step": "align_slot", "text": "use the slot view"},
    ]
    r = trust_report(entries)["steps"]["align_slot"]
    assert (r["refused_by_interlock"], r["rejected"], r["failed"]) == (1, 1, 1)
    assert r["feedback"] == ["wrong slot", "use the slot view"]


def test_journal_roundtrip_and_torn_line(tmp_path):
    j = Journal(tmp_path / "sub" / "j.jsonl")
    j.write("teach", key="a", value=1, approved=True)
    j.write("teach", key="a", value=2, approved=False)
    with j.path.open("a") as fh:
        fh.write('{"kind": "move", "step"')  # interrupted write
    assert j.taught() == {"a": 1}
    assert len(j.entries()) == 2
