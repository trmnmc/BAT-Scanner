"""Fit helpers for the Top Picks model (scraper/picks_fit.py). Synthetic data only."""

import random

import pytest

from scraper import picks_fit as F


def test_fit_close_model_recovers_known_coefs():
    rnd = random.Random(7)
    beta = [0.3, 0.5, -0.05, -0.2, 0.1, 0.15, -0.1, 0.02, 0.03, -0.01, 0.01, 0.04, 0.2]
    rows = []
    for _ in range(400):
        x = [1.0] + [rnd.uniform(-2, 2) for _ in range(12)]
        rows.append({"x": x, "y": sum(a * b for a, b in zip(beta, x))})
    got = F.fit_close_model(rows, ridge=0.0)
    assert got == pytest.approx(beta, abs=1e-6)
    shrunk = F.fit_close_model(rows, ridge=0.5)
    assert abs(shrunk[1]) < abs(got[1])          # ridge shrinks slopes, not the intercept


def test_fit_mileage_adjust_centres_and_drops_thin_bands():
    rows = ([{"band": "lt3k", "resid": 0.1}] * 40 + [{"band": "18k+", "resid": -0.3}] * 40
            + [{"band": "3k-7.5k", "resid": 0.5}] * 10)
    adj = F.fit_mileage_adjust(rows, min_rows=30)
    assert adj["lt3k"] == pytest.approx(0.0)
    assert adj["18k+"] == pytest.approx(-0.4)
    assert adj["3k-7.5k"] == 0.0                 # 10 rows is too thin to trust
    assert set(adj) == {"lt3k", "3k-7.5k", "7.5k-12k", "12k-18k", "18k+", "unknown"}


def test_daily_top_respects_floor_and_n():
    rows = [{"day": d, "score": s, "eligible": e, "id": i}
            for i, (d, s, e) in enumerate([("a", 0.5, True), ("a", 0.4, True), ("a", 0.3, True),
                                           ("a", 0.9, False), ("a", 0.05, True),
                                           ("b", 0.2, True), ("b", None, True)])]
    top = F.daily_top(rows, n=2, floor=0.1)
    assert [r["id"] for r in top] == [0, 1, 5]


def test_summarize_counts_outcomes():
    picks = [{"sold": 80, "value": 100}, {"sold": 90, "value": 100}, {"sold": 120, "value": 100},
             {"sold": None, "value": 100}]
    s = F.summarize(picks)
    assert s["picks"] == 4 and s["with_outcome"] == 3
    assert s["hit_rate"] == pytest.approx(1 / 4)          # a pick with no sale counts as a miss
    assert s["hit_rate_when_sold"] == pytest.approx(1 / 3)  # only 80 is at or under 85
    assert s["over_value_rate"] == pytest.approx(1 / 3)   # 120 is over the value
    assert s["no_outcome_rate"] == pytest.approx(1 / 4)
    assert F.summarize([])["hit_rate"] is None


def test_fit_mileage_adjust_thin_high_bands_inherit_the_band_below():
    rows = ([{"band": "lt3k", "resid": 0.0}] * 40 + [{"band": "7.5k-12k", "resid": -0.3}] * 40
            + [{"band": "12k-18k", "resid": 0.4}] * 5 + [{"band": "unknown", "resid": 0.2}] * 5)
    adj = F.fit_mileage_adjust(rows, min_rows=30)
    assert adj["7.5k-12k"] == pytest.approx(-0.3)
    assert adj["12k-18k"] == pytest.approx(-0.3)        # 5 rows: too thin, inherits the band below
    assert adj["18k+"] == pytest.approx(-0.3)           # no rows: inherits too
    assert adj["unknown"] == 0.0                        # unknown has no band below


def test_fit_sale_rates_by_reserve_and_gap():
    def rows(nr, gap, sold, n):
        return [{"nr": nr, "gap": gap, "sold": 1 if sold else None}] * n
    data = (rows(True, 0.3, True, 40)
            + rows(False, 0.2, True, 26) + rows(False, 0.2, False, 14)       # 65% sell
            + rows(False, 0.4, True, 20) + rows(False, 0.4, False, 20)       # 50% sell
            + rows(False, 0.6, True, 3))                                     # too thin
    got = F.fit_sale_rates(data, gap_edges=(0.35, 0.5), min_rows=30)
    assert got["no_reserve"] == 1.0
    assert got["reserve"] == [{"min_gap": 0.0, "rate": 0.65}, {"min_gap": 0.35, "rate": 0.5},
                              {"min_gap": 0.5, "rate": 0.5}]        # the thin band inherits the one below


def test_first_per_car_keeps_the_earliest_pick():
    picks = [{"id": 1, "day": "b"}, {"id": 2, "day": "a"}, {"id": 1, "day": "a"}]
    assert F.first_per_car(picks) == [{"id": 2, "day": "a"}, {"id": 1, "day": "a"}]


def test_choose_floor_uses_per_car_hit_rate_and_a_minimum_count():
    def r(i, day, score, sold):
        return {"id": i, "day": day, "score": score, "eligible": True, "sold": sold, "value": 100}
    rows = [r(1, "a", 0.5, 80), r(2, "a", 0.3, 120), r(3, "b", 0.5, 80), r(4, "b", 0.3, 120),
            r(1, "b", 0.5, 80)]
    assert F.choose_floor(rows, floors=(0.2, 0.4), n=12, min_per_day=1) == 0.4
    assert F.choose_floor(rows, floors=(0.2, 0.4), n=12, min_per_day=2) == 0.2
