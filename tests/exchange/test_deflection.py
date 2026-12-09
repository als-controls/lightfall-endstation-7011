"""Dock deflection on the recorded retrieve from LL pos1."""
import pytest

from lightfall_endstation_7011.exchange.vision import DeflectionLevel, DeflectionTracker

from .conftest import DOCK_EDGE_ROI

PX_PER_MM = 9.2  # half-scale fixtures


@pytest.fixture
def tracker(frames):
    t = DeflectionTracker(DOCK_EDGE_ROI, PX_PER_MM, contact_mm=0.04, soft_mm=0.25, hard_mm=0.4)
    t.set_baseline(frames["v1_approach"])
    return t


def test_baseline_reads_free(tracker, frames):
    reading = tracker.measure(frames["v1_approach"])
    assert reading.deflection_px == pytest.approx(0.0, abs=0.01)
    assert reading.level is DeflectionLevel.FREE


@pytest.mark.parametrize("name", ["v1_contact_open", "v1_closed"])
def test_contact_pushes_dock_up(tracker, frames, name):
    reading = tracker.measure(frames[name])
    assert 0.08 < reading.deflection_mm < 0.16
    assert reading.level is DeflectionLevel.CONTACT


def test_extraction_pulls_dock_down(tracker, frames):
    reading = tracker.measure(frames["v1_extracting"])
    assert -0.25 < reading.deflection_mm < -0.12
    assert reading.level is DeflectionLevel.CONTACT


def test_dock_returns_near_baseline_after_extraction(tracker, frames):
    reading = tracker.measure(frames["v1_parked"])
    assert abs(reading.deflection_mm) < 0.04
    assert reading.level is DeflectionLevel.FREE


def test_thresholds_escalate(frames):
    strict = DeflectionTracker(DOCK_EDGE_ROI, PX_PER_MM, contact_mm=0.02, soft_mm=0.05, hard_mm=0.15)
    strict.set_baseline(frames["v1_approach"])
    assert strict.measure(frames["v1_contact_open"]).level is DeflectionLevel.SOFT
    assert strict.measure(frames["v1_extracting"]).level is DeflectionLevel.HARD


def test_measure_requires_baseline(frames):
    t = DeflectionTracker(DOCK_EDGE_ROI, PX_PER_MM, contact_mm=0.04, soft_mm=0.25, hard_mm=0.4)
    with pytest.raises(RuntimeError):
        t.measure(frames["v1_approach"])


def test_threshold_order_enforced():
    with pytest.raises(ValueError):
        DeflectionTracker(DOCK_EDGE_ROI, PX_PER_MM, contact_mm=0.3, soft_mm=0.2, hard_mm=0.4)
