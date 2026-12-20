"""Top Picks ranking tests (scraper/picks.py). Synthetic data only, no network."""

import math

import pytest

from scraper import picks as P

NOW = 1_800_000_000          # 2027-01-15 UTC
DAY = 86400
H = 3600

MODEL = {
    "model_version": "picks.test",
    "window_hours": 48,
    "score_floor": 0.10,
    "top_n": 12,
    "impute": {"watchers_log": 5.5, "comments_log": 2.5},
    # zero coefs except the intercept: likely close = bid * e^0.4 (about 1.49x the bid)
    "coefs": [0.4] + [0.0] * 12,
    "mileage_adjust": {"18k+": -0.2},
    "sale_rate": {"no_reserve": 1.0, "reserve": 0.6},
}


def comp(price, *, year=2005, title=None, cid=None, sold_ago_days=30,
         make="bmw", model="m3"):
    return {"id": cid if cid is not None else price + year, "price": price, "year": year,
            "title": title or f"{year} BMW M3 Coupe 6-Speed",
            "sold_ts": NOW - sold_ago_days * DAY,
            "canonical_make": make, "canonical_model": model}


def pool(n=8, base=30000, **kw):
    return [comp(base + 1000 * i, cid=100 + i, **kw) for i in range(n)]


def car(*, bid=15000, title="2005 BMW M3 Competition Package Coupe 6-Speed", year=2005,
        hours=20, no_reserve=True, currency="USD", watchers=600, comments=40, miles=60000,
        tmu=False, condition=None, conf="high", make="bmw", model="m3", cid=1):
    return {
        "id": cid, "title": title, "year": year,
        "make": {"slug": make, "name": make}, "models": [{"slug": model, "name": model}],
        "bid": {"amount": bid, "currency": currency},
        "flags": {"no_reserve": no_reserve},
        "engagement": {"watchers": watchers, "comments": comments, "views": None},
        "details": {"miles": miles, "tmu": tmu, "condition": condition or []},
        "vehicle_identity": {"canonical_make": make, "canonical_model": model, "confidence": conf},
        "_ends_ts": NOW + hours * H,
        "listing_url": "https://bringatrailer.com/listing/x/",
    }


# --- title features -------------------------------------------------------------------------

def test_title_features_reads_mileage_and_gearbox():
    f = P.title_features("30k-Mile 2013 Maserati GranTurismo Convertible")
    assert f["miles"] == 30000
    assert f["manual"] is False
    g = P.title_features("2,200-Mile 2005 BMW M3 Coupe 6-Speed")
    assert g["miles"] == 2200 and g["manual"] is True
    k = P.title_features("34k-Kilometer 1998 Suzuki Carry Pickup 4WD 5-Speed")
    assert k["miles"] == pytest.approx(34000 * 0.621, rel=0.01)
    assert P.title_features("1957 MG MGA Roadster Project")["project"] is True
    assert "2013" not in f["tokens"] and "granturismo" in f["tokens"]


# --- comp value -----------------------------------------------------------------------------

def test_comp_value_ignores_future_and_self():
    comps = pool() + [comp(900000, cid=1), comp(900000, cid=999, sold_ago_days=-3)]
    idx = P.build_index(comps)
    v = P.comp_value(("bmw", "m3"), "2005 BMW M3 Coupe 6-Speed", 2005, 60000,
                     index=idx, now=NOW, exclude_id=1)
    assert v["n"] == 8                      # the self comp (id 1) and the future sale are skipped
    assert 30000 <= v["p25"] <= v["mid"] <= v["p75"] <= 37000


def test_comp_value_needs_five_comps():
    idx = P.build_index(pool(n=4))
    assert P.comp_value(("bmw", "m3"), "2005 BMW M3", 2005, None, index=idx, now=NOW) is None
    idx = P.build_index(pool(n=8, year=1990))          # all outside the 7-year span
    assert P.comp_value(("bmw", "m3"), "2005 BMW M3", 2005, None, index=idx, now=NOW) is None


def test_comp_value_prefers_similar_titles():
    comps = ([comp(20000, cid=i, title="2005 BMW M3 Convertible SMG") for i in range(6)]
             + [comp(40000, cid=50 + i, title="2005 BMW M3 Competition Package Coupe 6-Speed")
                for i in range(6)])
    v = P.comp_value(("bmw", "m3"), "2005 BMW M3 Competition Package Coupe 6-Speed", 2005,
                     None, index=P.build_index(comps), now=NOW)
    assert v["mid"] == pytest.approx(40000)


# --- mileage bands --------------------------------------------------------------------------

def test_mileage_band_edges():
    assert P.mileage_band(None, 2005, 2027) == "unknown"
    assert P.mileage_band(50000, None, 2027) == "unknown"
    assert P.mileage_band(2999 * 22, 2005, 2027) == "lt3k"
    assert P.mileage_band(3000 * 22, 2005, 2027) == "3k-7.5k"
    assert P.mileage_band(12000 * 22, 2005, 2027) == "12k-18k"
    assert P.mileage_band(18000 * 22, 2005, 2027) == "18k+"
    assert P.mileage_band(5000, 2027, 2027) == "3k-7.5k"      # age floors at one year


# --- close features -------------------------------------------------------------------------

def test_close_features_imputes_missing_engagement():
    f = P.close_features(bid=10000, value=20000, p25=18000, p75=22000, hours=12,
                         no_reserve=True, watchers=None, comments=None,
                         impute=MODEL["impute"])
    assert len(f) == 13 and f[0] == 1.0
    assert f[1] == pytest.approx(math.log(2))
    assert f[7] == 5.5 and f[9] == 1.0 and f[11] == 2.5
    g = P.close_features(bid=10, value=1e6, p25=1, p75=1, hours=0, no_reserve=False,
                         watchers=0, comments=0, impute=MODEL["impute"])
    assert g[1] == 4.0 and g[9] == 0.0 and g[7] == 0.0   # gap clamps at 4; zero watchers is real


# --- exclusions -----------------------------------------------------------------------------

@pytest.mark.parametrize("kw,code", [
    ({"currency": "EUR"}, "non_usd"),
    ({"bid": None}, "no_bid"),
    ({"conf": "low"}, "identity"),
    ({"year": None}, "identity"),
    ({"title": "2006 Harley-Davidson Road King", "make": "harley-davidson", "model": "road-king"},
     "not_a_car"),
    ({"title": "1974 Honda CB750", "make": "honda", "model": "cb750"}, "not_a_car"),
    ({"title": "1974 BMW R90/6", "model": "r90-6"}, "not_a_car"),
    ({"title": "1966 Taco 22 Minibike", "make": "taco", "model": "22"}, "not_a_car"),
    ({"condition": ["salvage-title"]}, "condition_risk"),
    ({"title": "1957 MG MGA Roadster Project"}, "condition_risk"),
    ({"tmu": True}, "tmu"),
])
def test_exclusions_codes(kw, code):
    c = car(**kw)
    val = {"n": 8, "ess": 9.0, "p25": 30000, "p75": 34000, "mid": 32000}
    assert code in P.exclusions(c, val)


def test_exclusions_thin_and_wide():
    c = car()
    assert "too_few_sales" in P.exclusions(c, None)
    assert "too_few_sales" in P.exclusions(c, {"n": 8, "ess": 3.0, "p25": 30000, "p75": 31000, "mid": 30500})
    assert "wide_spread" in P.exclusions(c, {"n": 9, "ess": 9.0, "p25": 20000, "p75": 40000, "mid": 30000})
    assert P.exclusions(c, {"n": 9, "ess": 9.0, "p25": 30000, "p75": 34000, "mid": 32000}) == []


@pytest.mark.parametrize("title", ["1988 BMW M3", "1993 Honda Civic Si", "1972 Triumph TR6",
                                   "1971 Buick Riviera Boattail", "1994 BMW 318i Touring Design Edition"])
def test_real_cars_are_cars(title):
    assert P.is_not_a_car(car(title=title)) is False


# --- evaluate -------------------------------------------------------------------------------

def _evaluate(c, comps=None):
    return P.evaluate(c, index=P.build_index(comps if comps is not None else pool()),
                      model=MODEL, now=NOW)


def test_evaluate_outside_window():
    for hours in (49, -1, None):
        c = car(hours=20)
        c["_ends_ts"] = None if hours is None else NOW + hours * H
        p = _evaluate(c)
        assert p == {"model_version": "picks.test", "eligible": False,
                     "excluded": ["not_closing_within_48h"]}


def test_evaluate_eligible_pick():
    p = _evaluate(car(bid=15000))
    assert p["eligible"] is True and p["excluded"] == []
    assert p["model_version"] == "picks.test"
    assert p["value"] == pytest.approx(33500, rel=0.05)
    assert p["likely_close"] == round(15000 * math.exp(0.4))
    assert p["ceiling"] == round(0.85 * p["value"])
    assert p["gap"] == pytest.approx(1 - p["likely_close"] / p["value"], abs=1e-3)
    assert p["sale_rate"] == 1.0 and p["score"] == p["gap"]
    assert p["less_proven"] is False and p["n_sales"] == 8


def test_evaluate_applies_mileage_adjustment():
    low = _evaluate(car(miles=60000))                  # ~2,700 mi/yr
    high = _evaluate(car(miles=500000))                # ~22,700 mi/yr -> 18k+ band, -0.2
    assert high["mileage_band"] == "18k+"
    assert high["value"] == pytest.approx(low["value"] * math.exp(-0.2), rel=0.02)


def test_evaluate_floor_and_likely_close_never_below_bid():
    p = _evaluate(car(bid=31000))                      # close ~46k > value ~33.5k
    assert p["eligible"] is False and "score_below_floor" in p["excluded"]
    m = dict(MODEL, coefs=[-1.0] + [0.0] * 12)
    q = P.evaluate(car(bid=15000), index=P.build_index(pool()), model=m, now=NOW)
    assert q["likely_close"] == 15000


def test_reserve_score_is_gap_times_sale_rate():
    nr = _evaluate(car(bid=15000, no_reserve=True))
    r = _evaluate(car(bid=15000, no_reserve=False))
    assert r["gap"] == pytest.approx(nr["gap"])
    assert r["sale_rate"] == 0.6
    assert r["score"] == pytest.approx(round(r["gap"] * 0.6, 4))


def test_evaluate_less_proven_under_10k():
    cheap = [comp(8000 + 200 * i, cid=100 + i) for i in range(8)]     # value about $8,600
    p = _evaluate(car(bid=3000), comps=cheap)
    assert p["less_proven"] is True and p["value"] < 10000


def test_evaluate_missing_engagement_not_zero():
    p = _evaluate(car(watchers=None, comments=None, miles=None))
    assert p["likely_close"] is not None
    assert not any("watcher" in r for r in p["reasons"])
    assert not any("miles" in r for r in p["reasons"])
    assert p["mileage_band"] == "unknown"


def test_reasons_name_what_is_known():
    p = _evaluate(car(watchers=612, miles=30000))
    assert "8 similar sales" in p["reasons"]
    assert "612 watchers" in p["reasons"]
    assert "30k miles" in p["reasons"]
    assert "Manual" in p["reasons"]


def test_no_banned_words_in_reasons():
    banned = ("undervalued", "overpriced", "buy", "bargain", "deal", "steal")
    for c in (car(), car(no_reserve=False), car(bid=3000)):
        for r in _evaluate(c)["reasons"]:
            assert not any(w in r.lower() for w in banned), r


# --- ranks and model loading ----------------------------------------------------------------

def test_assign_ranks_orders_by_score():
    cars = [car(cid=i, bid=b) for i, b in ((1, 19000), (2, 12000), (3, 31000), (4, 16000))]
    idx = P.build_index(pool())
    for c in cars:
        c["pick"] = P.evaluate(c, index=idx, model=MODEL, now=NOW)
    assert P.assign_ranks(cars) == 3
    assert [c["pick"]["rank"] for c in cars] == [3, 1, None, 2]


def test_load_model_rejects_bad_files(tmp_path):
    assert P.load_model(str(tmp_path / "missing.json")) is None
    bad = tmp_path / "bad.json"
    bad.write_text('{"coefs": [1, 2]}')
    assert P.load_model(str(bad)) is None
    good = tmp_path / "good.json"
    import json
    good.write_text(json.dumps(MODEL))
    assert P.load_model(str(good))["score_floor"] == 0.10


# --- final-review fixes ---------------------------------------------------------------------

def test_out_of_window_block_stays_small_after_ranking():
    far = car(cid=9, hours=100)
    far["pick"] = _evaluate(far)
    near = car(cid=1, bid=15000)
    near["pick"] = _evaluate(near)
    P.assign_ranks([far, near])
    assert set(far["pick"]) == {"model_version", "eligible", "excluded"}
    assert near["pick"]["rank"] == 1


@pytest.mark.parametrize("title,flag", [
    ("Modified 2011 Ferrari 458 Italia", "modified"),
    ("LS1-Powered 1969 Mercedes-Benz 280SL", "engine-swap"),
    ("383-Powered 1957 Chevrolet Bel Air", "engine-swap"),
    ("1967 Shelby GT500 Tribute", "tribute"),
])
def test_title_risk_flags_exclude_even_without_listing_details(title, flag):
    c = car(title=title)
    c["details"] = None                          # not enriched: no listing bullets
    val = {"n": 8, "ess": 9.0, "p25": 30000, "p75": 34000, "mid": 32000}
    assert "condition_risk" in P.exclusions(c, val)


def test_c10_custom_deluxe_is_not_a_risk():
    c = car(title="1972 Chevrolet C10 Custom Deluxe 4-Speed")
    val = {"n": 8, "ess": 9.0, "p25": 30000, "p75": 34000, "mid": 32000}
    assert "condition_risk" not in P.exclusions(c, val)


@pytest.mark.parametrize("kw", [{"conf": "low"}, {"currency": "EUR"}, {"bid": None},
                                {"title": "2006 Harley-Davidson Road King", "make": "harley-davidson",
                                 "model": "road-king"}])
def test_untrusted_identity_or_price_gets_no_value(kw):
    p = _evaluate(car(**kw))
    assert p["eligible"] is False
    for k in ("value", "value_low", "value_high", "likely_close", "ceiling", "score", "gap"):
        assert p[k] is None, k


def test_comp_value_weights_by_mileage_when_both_known():
    low = [comp(250000, cid=i, year=2007, make="ferrari", model="f430",
                title="5k-Mile 2007 Ferrari F430 Spider") for i in range(6)]
    plain = [comp(150000, cid=50 + i, year=2007, make="ferrari", model="f430",
                  title="2007 Ferrari F430 Spider") for i in range(6)]
    idx = P.build_index(low + plain)
    v48 = P.comp_value(("ferrari", "f430"), "2007 Ferrari F430 Spider", 2007, 48000, index=idx, now=NOW)
    v5 = P.comp_value(("ferrari", "f430"), "2007 Ferrari F430 Spider", 2007, 5000, index=idx, now=NOW)
    assert v48["mid"] == pytest.approx(150000)
    assert v5["mid"] == pytest.approx(250000)
    assert v48["comp_miles_median"] == 5000


def test_low_miles_reason_needs_comps_with_more_miles():
    f430 = [comp(150000, cid=i, year=2007, make="ferrari", model="f430",
                 title=f"{k}k-Mile 2007 Ferrari F430") for i, k in enumerate((5, 8, 12, 15, 20, 25))]
    c = car(title="2007 Ferrari F430", year=2007, make="ferrari", model="f430", miles=48000,
            bid=80000)
    assert not any("Low miles" in r for r in _evaluate(c, comps=f430)["reasons"])
    c5 = dict(c, details={"miles": 4000, "tmu": False, "condition": []})
    assert "Low miles for its age" in _evaluate(c5, comps=f430)["reasons"]
    assert not any("Low miles" in r for r in _evaluate(car(miles=60000))["reasons"])  # no known comp miles


def test_reserve_sale_rate_falls_with_the_gap():
    m = dict(MODEL, sale_rate={"no_reserve": 0.99, "reserve": [
        {"min_gap": 0.0, "rate": 0.65}, {"min_gap": 0.35, "rate": 0.5}]})
    assert P.sale_rate_for(m, no_reserve=True, gap=0.6) == 0.99
    assert P.sale_rate_for(m, no_reserve=False, gap=0.2) == 0.65
    assert P.sale_rate_for(m, no_reserve=False, gap=0.4) == 0.5
    assert P.sale_rate_for(MODEL, no_reserve=False, gap=0.4) == 0.6       # a flat rate still works


@pytest.mark.parametrize("patch", [
    {"impute": {"watchers_log": 5.0}},
    {"mileage_adjust": {"lt3k": "x"}},
    {"score_floor": None},
    {"window_hours": "48"},
    {"sale_rate": {"no_reserve": 1.0, "reserve": [{"min_gap": 0.0}]}},
])
def test_load_model_rejects_models_that_would_fail_later(tmp_path, patch):
    import json
    f = tmp_path / "m.json"
    f.write_text(json.dumps(dict(MODEL, **patch)))
    assert P.load_model(str(f)) is None
