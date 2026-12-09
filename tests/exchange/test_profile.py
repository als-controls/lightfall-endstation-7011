import numpy as np
import pytest

from lightfall_endstation_7011.exchange.vision import Roi, profile_shift


def _profile(n=300, seed=0):
    rng = np.random.default_rng(seed)
    x = np.arange(n, dtype=float)
    return sum(rng.normal() * np.exp(-((x - c) ** 2) / 18.0) for c in rng.uniform(0, n, 25))


@pytest.mark.parametrize("true_shift", [-7.3, -1.0, 0.0, 0.42, 3.75])
def test_recovers_subpixel_shift(true_shift):
    ref = _profile()
    x = np.arange(ref.size, dtype=float)
    cur = np.interp(x - true_shift, x, ref)
    result = profile_shift(ref, cur, max_lag=20)
    assert result.shift_px == pytest.approx(true_shift, abs=0.08)
    assert result.score > 0.98
    assert not result.at_limit


def test_shift_beyond_max_lag_is_not_mistaken_for_a_small_one():
    ref = _profile()
    cur = np.roll(ref, 30)
    result = profile_shift(ref, cur, max_lag=10)
    assert result.at_limit or result.score < 0.5


def test_rejects_mismatched_profiles():
    with pytest.raises(ValueError):
        profile_shift(np.zeros(100), np.zeros(90))
    with pytest.raises(ValueError):
        profile_shift(np.zeros(30), np.zeros(30), max_lag=20)


def test_roi_validation():
    with pytest.raises(ValueError):
        Roi(0.5, 0.0, 0.4, 1.0)
    with pytest.raises(ValueError):
        Roi(0.0, 0.0, 1.0, 1.0).crop(np.zeros((4, 4, 3)))
