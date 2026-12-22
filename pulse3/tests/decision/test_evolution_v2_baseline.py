"""Unit tests for E102 evolved baseline-v2 PIT indicator kernels, recipes, and Nexus TugOfWar v2."""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from pulse.application import bindings as B
from pulse.application import release_service as R
from pulse.domain.arena.top_papers_2026 import DailyStockBarSlice, score_jfqa2025_micro_tug_of_war
from pulse.domain.features import definitions as F
from pulse.domain.features import indicators as ind


def test_e102_chase_excess_is_strictly_asymmetric():
    # Falling knife (-10%) gets 0.0 (no bonus); flat/small gain (+2%) gets 0.0; limit-up (+10%) gets +0.07
    closes = [10.0, 9.0, 9.18, 10.098]
    out = ind.chase_excess(closes, n=1, threshold=0.03)
    assert out[0] is None
    assert out[1] == 0.0
    assert out[2] == 0.0
    assert math.isclose(out[3], 0.07, abs_tol=1e-6)


def test_e102_tug_of_war_warmup_null_reset_and_sign():
    # Pure overnight accumulation (+1% gap up, flat intraday) -> positive tug_of_war
    n = 25
    opens = [10.0]
    closes = [10.0]
    for i in range(1, n):
        o = closes[-1] * (1.012 if i % 2 == 0 else 1.008)
        c = o * 0.999
        opens.append(o)
        closes.append(c)
    out = ind.tug_of_war(opens, closes, n=20)
    assert all(v is None for v in out[:20])
    assert out[20] is not None and out[20] > 0.0

    # Insert a gap (None) -> must reset warm-up cleanly, never forward-fill!
    closes_gap = list(closes)
    closes_gap[10] = None
    out_gap = ind.tug_of_war(opens, closes_gap, n=20)
    assert out_gap[20] is None and out_gap[-1] is None


def test_e102_smooth_trend_and_log_amount_avg():
    closes = [10.0 * (1.003 ** i) for i in range(70)]
    vols = [1_000_000.0] * 70
    st = ind.smooth_trend(closes, n=60)
    assert all(v is None for v in st[:60])
    assert st[60] is not None and st[60] > 0.0

    la = ind.log_amount_avg(closes, vols, n=20)
    assert all(v is None for v in la[:19])
    assert la[19] is not None and la[19] > math.log(10_000_000.0)


def test_e102_definitions_recipes_and_horizons_v2_wire_consistent():
    for fid in ("tug_of_war", "smooth_trend", "log_amount_avg", "chase_excess"):
        assert fid in F.DEFINITIONS
    for rid in ("tug_of_war_20", "smooth_trend_60", "log_amount_20", "chase_excess_1", "chase_excess_5"):
        assert rid in B.RECIPES
        assert B.RECIPES[rid].shared_id in F.DEFINITIONS

    assert len(R.HORIZONS) == 3
    for h in R.HORIZONS:
        assert h.version == "v2"
        assert h.policy_version == f"baseline-explainable-{h.horizon_id}-v2"
        # Every feature must exist in RECIPES and have a unique source_group
        groups = [grp for _, _, _, grp in h.features]
        assert len(groups) == len(set(groups))
        for fid, direction, weight, _ in h.features:
            assert fid in B.RECIPES
            assert direction in (1, -1)
            assert float(weight) > 0
        # Ensure volume_ratio_5 is inverted (-1 cooling, never +1 volume spike chase)
        vr = [d for fid, d, _, _ in h.features if fid == "volume_ratio_5"]
        assert vr == [-1]


def test_e102_nexus_tug_of_war_penalizes_limit_up_chaser():
    # Two identical steady stocks except stock-chase jumped +9.9% on the final day on 4x volume
    n = 25
    base_o = [10.0 + 0.02 * i for i in range(n)]
    base_h = [o * 1.005 for o in base_o]
    base_l = [o * 0.995 for o in base_o]
    base_c = [o * 1.001 for o in base_o]
    base_v = [500_000.0] * n

    chase_o = list(base_o)
    chase_h = list(base_h)
    chase_l = list(base_l)
    chase_c = list(base_c)
    chase_v = list(base_v)
    chase_c[-1] = chase_c[-2] * 1.099
    chase_h[-1] = chase_c[-1]
    chase_v[-1] = 2_000_000.0

    s_clean = DailyStockBarSlice("clean", "600001", "bank", tuple(base_o), tuple(base_h), tuple(base_l), tuple(base_c), tuple(base_v))
    s_chase = DailyStockBarSlice("chase", "600002", "bank", tuple(chase_o), tuple(chase_h), tuple(chase_l), tuple(chase_c), tuple(chase_v))
    scores = score_jfqa2025_micro_tug_of_war([s_clean, s_chase])
    assert scores["clean"] > scores["chase"]
    bad = replace(s_clean, instrument_id="broken", volumes=(*s_clean.volumes[:-1], math.nan))
    assert score_jfqa2025_micro_tug_of_war([bad, s_clean, s_chase]) == scores


@pytest.mark.parametrize("invalid", [None, 0.0, -1.0, math.nan, math.inf])
def test_e102_warmup_restarts_after_invalid_price(invalid):
    series = [9.0, 10.0, invalid, 12.0, 13.0, 14.0]
    for output in (ind.tug_of_war(series, series, 2), ind.smooth_trend(series, 2), ind.chase_excess(series, 2)):
        assert output[:5] == [None] * 5
        assert math.isfinite(output[5])


def test_e102_long_series_matches_reference_across_gaps_and_block_boundaries():
    n = 20
    prices = [100.0 + math.sin(i / 6) for i in range(2500)]
    prices[853] = None
    trend = ind.smooth_trend(prices, n)
    tow = ind.tug_of_war(prices, prices, n)
    for i, (change, std) in enumerate(zip(ind.roc(prices, n), ind.ret_std(prices, n))):
        if std is None:
            assert trend[i] is tow[i] is None
            continue
        scale = max(std, 0.005)
        assert trend[i] == pytest.approx(change / scale, abs=1e-12)
        assert tow[i] == pytest.approx(math.log(prices[i] / prices[i - n]) / scale, abs=1e-12)


@pytest.mark.parametrize("floor", [0.0, -1.0, math.nan, math.inf])
def test_e102_rejects_invalid_scaling_and_thresholds(floor):
    with pytest.raises(ValueError):
        ind.smooth_trend([], vol_floor=floor)
    with pytest.raises(ValueError):
        ind.tug_of_war([], [], vol_floor=floor)
    with pytest.raises(ValueError):
        ind.chase_excess([], n=0, threshold=floor)
