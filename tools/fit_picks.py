#!/usr/bin/env python3
"""Fit and backtest the Top Picks model from the daily snapshots in git history.

    python tools/fit_picks.py                 # fit + backtest, print the report
    python tools/fit_picks.py --write         # ... and write scraper/picks_model.json
    python tools/fit_picks.py --cache FILE    # save/reuse the extracted rows (faster reruns)

How it works:
  1. Every committed version of data/auctions.json is one board snapshot. For each live car that
     closes within 48 hours of its snapshot we compute, with the SAME code the pipeline runs
     (scraper/picks.py), its comp value from sales BEFORE that snapshot and its quality check.
  2. The outcome is the car's real sold price in data/comps.json (None = no sale found: reserve
     not met, withdrawn, or missed by the harvest).
  3. Time split: the first 60% of snapshots train the mileage bands, the closing-price model and
     the sale rates (how often a no-reserve / reserve pick sold at all, by gap). The score floor is
     chosen on the last quarter of those training snapshots, never on the test. A 48-hour gap
     separates training from test.
  4. Each test snapshot picks its top 12 eligible cars, sold or not, exactly as the page would. A
     pick is a hit when it sold at or under 85% of its value; a pick that did not sell is a miss.
     Each car counts once. To avoid grading a pick against the same value that chose it, the
     headline number picks with one half of the past sales and grades with the other half (both
     ways). Baselines are graded the same way.
  5. The shipped numbers are then refitted on all snapshots. The test results go in the model file.

Offline: git history is local. Never writes anything under data/.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import os
import statistics
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scraper import comps as comps_mod  # noqa: E402
from scraper import identity  # noqa: E402
from scraper import picks as P  # noqa: E402
from scraper import picks_fit as F  # noqa: E402

MODEL_VERSION = "picks.1"
WINDOW_HOURS = 48
TRAIN_SHARE = 0.6
TOP_N = 12
FLOORS = (0.10, 0.15, 0.20, 0.25)
MIN_PICKS_PER_DAY = 4
GAP_REF = 0.10                  # sale rates are measured on eligible cars with at least this gap
SPLIT_GAP_S = 48 * 3600         # gap between training and test snapshots
OUTCOME_MARGIN_S = 24 * 3600    # extra wait after the window before a snapshot's outcomes count
VALUE_BANDS = ((0, 10_000), (10_000, 25_000), (25_000, 50_000), (50_000, 100_000),
               (100_000, float("inf")))
MODEL_PATH = os.path.join(ROOT, "scraper", "picks_model.json")


def _iso_ts(s):
    return _dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _git(*args):
    return subprocess.check_output(["git", "-C", ROOT, *args])


def snapshot_commits():
    shas = _git("log", "--format=%H", "--", "data/auctions.json").decode().split()
    return list(reversed(shas))


def _half_index(pool, parity):
    return P.build_index([c for c in pool if isinstance(c.get("id"), int) and c["id"] % 2 == parity])


def extract_rows(pool, sold, *, window_hours=WINDOW_HOURS, log=print):
    """One row per live car per snapshot within the window. `val` uses all past sales; `val_a` and
    `val_b` use one half each (split by sale id), for held-out grading."""
    indexes = {"": P.build_index(pool), "_a": _half_index(pool, 0), "_b": _half_index(pool, 1)}
    rows, seen = [], set()
    commits = snapshot_commits()
    for i, sha in enumerate(commits, 1):
        try:
            snap = json.loads(_git("show", f"{sha}:data/auctions.json"))
        except (subprocess.CalledProcessError, ValueError):
            continue
        sa = snap.get("scraped_at")
        if not sa or sa in seen:
            continue
        seen.add(sa)
        now = _iso_ts(sa)
        now_year = P._year_of(now)
        for car in snap.get("auctions") or []:
            ends = P._ends_ts(car)
            if ends is None or not (0 < (ends - now) / 3600 <= window_hours):
                continue
            title, year = car.get("title", ""), car.get("year")
            miles = P._known_miles(car)
            key = identity.car_canonical(car)
            tf = P.title_features(title)
            bid = car.get("bid") or {}
            eng = car.get("engagement") or {}
            row = {
                "id": car.get("id"), "title": title, "day": sa, "snap": now, "ends": ends,
                "hours": (ends - now) / 3600, "bid": bid.get("amount"), "cur": bid.get("currency"),
                "nr": bool((car.get("flags") or {}).get("no_reserve")),
                "watchers": eng.get("watchers"), "comments": eng.get("comments"),
                "band": P.mileage_band(miles if miles is not None else tf["miles"], year, now_year),
                "opp": (car.get("opportunity") or {}).get("score"),
                "sold": sold.get(car.get("id")),
            }
            for sfx, idx in indexes.items():
                val = None
                if key[0] and key[1] and isinstance(year, int):
                    val = P.comp_value(key, title, year, miles, index=idx, now=now,
                                       exclude_id=car.get("id"))
                row["val" + sfx] = val
                row["excl" + sfx] = P.exclusions(car, val)
            rows.append(row)
        if i % 25 == 0:
            log(f"  read {i}/{len(commits)} snapshots, {len(rows)} rows")
    return rows


def _usable(r, vk="val"):
    return (r.get(vk) is not None and r["cur"] == "USD" and isinstance(r["bid"], (int, float))
            and r["bid"] > 0)


def _value(r, adj, vk="val"):
    a = math.exp(adj.get(r["band"], 0.0))
    return r[vk]["mid"] * a, r[vk]["p25"] * a, r[vk]["p75"] * a


def _features(r, adj, impute, vk="val"):
    value, lo, hi = _value(r, adj, vk)
    return P.close_features(bid=r["bid"], value=value, p25=lo, p75=hi, hours=r["hours"],
                            no_reserve=r["nr"], watchers=r["watchers"], comments=r["comments"],
                            impute=impute)


def fit(rows):
    train = [r for r in rows if _usable(r) and r["sold"]]
    adj = F.fit_mileage_adjust([{"band": r["band"], "resid": math.log(r["sold"] / r["val"]["mid"])}
                                for r in train])
    impute = {
        "watchers_log": round(statistics.median(math.log1p(r["watchers"]) for r in train
                                                if r["watchers"] is not None), 4),
        "comments_log": round(statistics.median(math.log1p(r["comments"]) for r in train
                                                if r["comments"] is not None), 4),
    }
    xy = [{"x": _features(r, adj, impute), "y": math.log(r["sold"] / r["bid"])} for r in train]
    coefs = [round(c, 6) for c in F.fit_close_model(xy)]
    model = {"mileage_adjust": adj, "impute": impute, "coefs": coefs, "rows": len(train),
             "sale_rate": {"no_reserve": 1.0, "reserve": 1.0}}
    # how often a pick-like car (eligible, a real predicted gap) sold at all, by reserve and gap
    ref = [r for r in score_rows(rows, model) if r["eligible"] and r["gap"] >= GAP_REF]
    model["sale_rate"] = F.fit_sale_rates(ref)
    return model


def score_rows(rows, model, vk="val"):
    out = []
    for r in rows:
        if not _usable(r, vk):
            continue
        value, _, _ = _value(r, model["mileage_adjust"], vk)
        close = P.predict_close(r["bid"], _features(r, model["mileage_adjust"], model["impute"], vk),
                                model["coefs"])
        gap = 1 - close / value
        rate = P.sale_rate_for(model, no_reserve=r["nr"], gap=gap)
        out.append(dict(r, value=value, likely=close, gap=gap, score=gap * rate,
                        eligible=not r["excl" + vk[3:]]))
    return out


def _round(s):
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in s.items()}


def _top_by(rows, key, n):
    by_day = {}
    for r in rows:
        if r.get(key) is not None:
            by_day.setdefault(r["day"], []).append(r)
    return [r for d in sorted(by_day) for r in sorted(by_day[d], key=lambda r: -r[key])[:n]]


def _regrade(picks, model, vk):
    """The same picks, graded against the value from the other half of the sales (None = cannot)."""
    out = []
    for r in picks:
        if r.get(vk) is not None:
            out.append(dict(r, value=_value(r, model["mileage_adjust"], vk)[0]))
    return out


def _held_out(select, model):
    """select(vk) -> picks chosen with half `vk`; graded on the other half, both ways, each car once."""
    graded = []
    for pick_vk, grade_vk in (("val_a", "val_b"), ("val_b", "val_a")):
        graded += _regrade(F.first_per_car(select(pick_vk)), model, grade_vk)
    return graded


def _split(days_sorted, share):
    cut = int(len(days_sorted) * share)
    first, rest = days_sorted[:cut], days_sorted[cut:]
    if first:
        last = _iso_ts(first[-1])
        rest = [d for d in rest if _iso_ts(d) >= last + SPLIT_GAP_S]
    return first, rest


def backtest(rows):
    days = sorted({r["day"] for r in rows})
    train_days, test_days = _split(days, TRAIN_SHARE)
    fit_days, val_days = _split(train_days, 0.75)
    in_days = lambda ds: [r for r in rows if r["day"] in set(ds)]          # noqa: E731

    floor = F.choose_floor(score_rows(in_days(val_days), fit(in_days(fit_days))), FLOORS, TOP_N,
                           MIN_PICKS_PER_DAY)
    model = fit(in_days(train_days))
    test_rows = in_days(test_days)
    test = score_rows(test_rows, model)
    n_days = max(1, len(test_days))

    def pick_with(vk):
        return F.daily_top(score_rows(test_rows, model, vk), TOP_N, floor)

    same_pool = F.daily_top(test, TOP_N, floor)
    held = _held_out(pick_with, model)

    def held_baseline(select):        # selection does not use our value; grade on each half
        chosen = F.first_per_car(select(score_rows(test_rows, model)))
        return _regrade(chosen, model, "val_a") + _regrade(chosen, model, "val_b")

    baselines = {
        "all_cars": _round(F.summarize(held_baseline(lambda t: t))),
        "no_reserve_cars": _round(F.summarize(held_baseline(lambda t: [r for r in t if r["nr"]]))),
        "opportunity_score_top": _round(F.summarize(held_baseline(lambda t: _top_by(t, "opp", TOP_N)))),
    }
    bands = {}
    for lo, hi in VALUE_BANDS:
        label = f"{lo // 1000}k+" if hi == float("inf") else f"{lo // 1000}k-{hi // 1000}k"
        bands[label] = _round(F.summarize([r for r in held if lo <= r["value"] < hi]))
    return {
        "method": ("Fit on the first 60% of daily snapshots (floor chosen on the last quarter of those), "
                   "48 h gap, test on the rest. Each test snapshot takes its top "
                   f"{TOP_N} eligible cars closing within {WINDOW_HOURS} h, sold or not; each car counts "
                   "once. Picks are chosen with one half of past sales and graded with the other half. "
                   "A hit = sold at or under 85% of the value; no sale = a miss."),
        "train_snapshots": len(train_days), "test_snapshots": len(test_days),
        "test_dates": len({d[:10] for d in test_days}),
        "test_from": test_days[0] if test_days else None, "test_to": test_days[-1] if test_days else None,
        "score_floor": floor,
        "picks": _round(dict(F.summarize(held), per_day=len(same_pool) / n_days)),
        "picks_same_pool": _round(F.summarize(F.first_per_car(same_pool))),
        "by_reserve": {"no_reserve": _round(F.summarize([r for r in held if r["nr"]])),
                       "reserve": _round(F.summarize([r for r in held if not r["nr"]]))},
        "by_value": bands,
        "baselines": baselines,
        "sample": [{"title": r["title"], "day": r["day"][:10], "bid": r["bid"],
                    "likely_close": round(r["likely"]), "value": round(r["value"]),
                    "sold": r["sold"]} for r in same_pool[-8:]],
    }


def _pct(x):
    return "—" if x is None else f"{x:.0%}"


def report(bt, final):
    out = [f"Backtest ({bt['test_snapshots']} test snapshots on {bt['test_dates']} dates, "
           f"{bt['test_from'][:10]} to {bt['test_to'][:10]}; fit on {bt['train_snapshots']} earlier ones)",
           f"Score floor chosen on validation: {bt['score_floor']:.2f}",
           "All rates: each car once, graded on held-out sales.", ""]
    line = "  {:<28} cars {:>5}  hit {:>4}  hit if sold {:>4}  over value {:>4}  no sale {:>4}"

    def fmt(name, s):
        return line.format(name, s["picks"], _pct(s["hit_rate"]), _pct(s["hit_rate_when_sold"]),
                           _pct(s["over_value_rate"]), _pct(s["no_outcome_rate"]))
    p = bt["picks"]
    out.append(fmt(f"Top {TOP_N} a day ({p['per_day']:.1f}/day)", p))
    out += [fmt(name.replace("_", " "), s) for name, s in bt["baselines"].items()]
    out.append(fmt("(picks, same-pool grading)", bt["picks_same_pool"]))
    out += ["", "  Picks by reserve and value:"]
    out += [fmt(name, s) for name, s in list(bt["by_reserve"].items()) + list(bt["by_value"].items())]
    out += ["", f"Final fit on all snapshots: {final['rows']} sold rows",
            f"  sale rate: {final['sale_rate']}",
            "  mileage adjust: " + ", ".join(f"{k} {v:+.3f}" for k, v in final["mileage_adjust"].items())]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fit and backtest the Top Picks model.")
    ap.add_argument("--write", action="store_true", help=f"write {os.path.relpath(MODEL_PATH, ROOT)}")
    ap.add_argument("--cache", help="JSON file to save/reuse the extracted rows")
    args = ap.parse_args(argv)

    pool = comps_mod.load_comps(os.path.join(ROOT, "data", "comps.json"))
    if not pool:
        print("No comps in data/comps.json.", file=sys.stderr)
        return 2
    last_sale = max(c["sold_ts"] for c in pool if c.get("sold_ts"))
    if args.cache and os.path.exists(args.cache):
        with open(args.cache, encoding="utf-8") as fh:
            rows = json.load(fh)
        print(f"Loaded {len(rows)} rows from {args.cache}")
    else:
        annotated = [identity.annotate_comp(c) for c in pool]
        sold = {c["id"]: c["price"] for c in pool if c.get("id") is not None and c.get("price")}
        print("Reading snapshots from git history…")
        rows = extract_rows(annotated, sold)
        if args.cache:
            with open(args.cache, "w", encoding="utf-8") as fh:
                json.dump(rows, fh)
    # outcomes are only knowable once every car in a snapshot could have closed and been harvested
    rows = [r for r in rows if r["snap"] + WINDOW_HOURS * 3600 + OUTCOME_MARGIN_S <= last_sale]
    if not rows:
        print("No snapshots with known outcomes.", file=sys.stderr)
        return 2

    bt = backtest(rows)
    final = fit(rows)
    print(report(bt, final))
    if bt["picks"]["hit_rate"] is None or bt["picks"]["hit_rate"] <= (
            bt["baselines"]["opportunity_score_top"]["hit_rate"] or 0):
        print("\nThe picks do not beat the Opportunity Score top list. Model NOT written.",
              file=sys.stderr)
        return 1
    if args.write:
        model = {
            "model_version": MODEL_VERSION,
            "fitted_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "window_hours": WINDOW_HOURS, "score_floor": bt["score_floor"], "top_n": TOP_N,
            "impute": final["impute"], "coefs": final["coefs"],
            "mileage_adjust": final["mileage_adjust"], "sale_rate": final["sale_rate"],
            "backtest": bt,
        }
        with open(MODEL_PATH, "w", encoding="utf-8") as fh:
            json.dump(model, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print(f"\nWrote {os.path.relpath(MODEL_PATH, ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
