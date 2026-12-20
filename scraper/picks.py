"""scraper/picks.py — Top Picks: rank the live cars that should close well under similar sales.

For each live car closing within the model's window (48 h), this module:

  1. values it from SAME make+model sales before now, weighting each comp by how similar it is
     (year, title words, gearbox, project or not, low-mileage class) — a weighted median, not a
     plain one, so a base model does not comp against a rare trim;
  2. corrects that value for miles per year (titles only name mileage when it is LOW, so a
     high-mileage car looked cheap against "unknown-mileage" comps), with per-band adjustments
     fitted on real sold outcomes;
  3. predicts the closing price from the current bid, the gap to the value, hours left, reserve,
     watchers and comments (a small linear model in log space, fitted by tools/fit_picks.py);
  4. drops risky cars (identity, not a car, condition, TMU, thin or scattered comps);
  5. scores it: gap = 1 - likely_close / value, and score = gap x the measured share of similar
     picks that sold (a reserve car often does not sell), then ranks eligible cars board-wide.

The fitted numbers live in scraper/picks_model.json (made and backtested by tools/fit_picks.py).
Everything is additive: each live car gets a `pick` block; no existing field changes. Missing data
is None, never 0. No network, no AI, no personal data.
"""

from __future__ import annotations

import datetime as _dt
import html as _html
import json
import math
import re
import statistics
from collections import Counter

from . import identity, parse

MODEL_FIELDS = ("model_version", "window_hours", "score_floor", "impute", "coefs", "mileage_adjust",
                "sale_rate")
N_FEATURES = 13

YEAR_SPAN = 7                 # comps within +/- this many model years
YEAR_DECAY = 2.5              # weight = exp(-|dyear| / YEAR_DECAY)
TITLE_SIM_WEIGHT = 5.0        # weight *= exp(TITLE_SIM_WEIGHT * idf-Jaccard)
GEARBOX_MISMATCH = 0.35
PROJECT_MISMATCH = 0.08
MILEAGE_CLASS_MISMATCH = 0.45
LOW_MPY = 3000                # under this many miles per year = low-mileage class
MILEAGE_RATIO_DECAY = 0.8     # both mileages known: weight *= exp(-0.8 * |ln((a+5k)/(b+5k))|)
MILEAGE_SMOOTH = 5000
MIN_KNOWN_COMP_MILES = 3      # "Low miles" needs at least this many comps with a stated mileage
MIN_COMPS = 5
MIN_EFFECTIVE_SALES = 8.0     # effective sample size of the weighted comps
MAX_SPREAD = 1.6              # p75 / p25 of the weighted comps
GAP_CLAMP = (-1.5, 4.0)
CEILING_FRACTION = 0.85       # "15% under" ceiling
LESS_PROVEN_BELOW = 10000     # the backtest did not show an edge under this value

RISK_FLAGS = {"salvage-title", "project", "engine-swap", "replica", "tribute", "kit-car",
              "modified", "restomod"}
# The same risk patterns the listing parser uses, run over the TITLE too: a title such as
# "LS1-Powered ..." or "Modified ..." flags a car even when its listing bullets do not.
_TITLE_RISK = [rx for flag, rx in parse._CONDITION_PATTERNS if flag in RISK_FLAGS]
UNTRUSTED = {"identity", "not_a_car", "non_usd", "no_bid"}   # no value at all for these
STOP = {"with", "and", "the", "for", "w", "years", "owned", "owner", "one", "family", "mile",
        "miles", "kilometer", "kilometers", "no", "reserve", "in", "by", "original", "single",
        "same", "since"}

_MILES_RE = re.compile(r"([\d,.]+)(k?)-(mile|kilometer)s?\b")
_MANUAL_RE = re.compile(r"\b[3-7]-speed\b")
_TOKEN_RE = re.compile(r"[a-z0-9.]+")
_YEAR_TOKEN_RE = re.compile(r"(18|19|20)\d\d")

# Not a car: motorcycle/powersport makes, bike models of makes that also build cars, and items.
_NOT_A_CAR_RE = re.compile(
    r"\b(ducati|harley-davidson|moto guzzi|vespa|ktm|husqvarna|kawasaki|yamaha|bultaco|norton|"
    r"aprilia|mv agusta|ski-doo|buell|royal enfield|bsa|lambretta|cushman|montesa|ossa)\b"
    r"|\bbmw (r|k)\d{2,4}|\bbmw s1000"
    r"|\bhonda (cb\d*|cbx|cbr\d*|z50\w*|ct\d+|xr\d+|gold ?wing)\b"
    r"|\bsuzuki (gs\d*|gsx\w*|rm\d+|tm\d+|ts\d+|rg\d+|hayabusa|katana)\b"
    r"|\btriumph (bonneville|thruxton|trident|tiger|t\d{3}|speed triple|rocket|scrambler)\b"
    r"|\b(minibike|mini trail|go-kart|golf cart|tractor|signs?|pedal car|helmet|gas pump|"
    r"motorcycles?|scooter|snowmobile|travel trailer|sidecar|fire engine|boat|airplane|aircraft)\b")

MILEAGE_BANDS = ("lt3k", "3k-7.5k", "7.5k-12k", "12k-18k", "18k+", "unknown")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def _norm_title(title: str) -> str:
    s = _html.unescape(title or "").lower()
    return s.replace("×", "x").replace("–", "-").replace("—", "-")


def _year_of(ts: float) -> int:
    return _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc).year


def _ends_ts(car):
    ts = _num(car.get("_ends_ts"))
    if ts is not None:
        return ts
    iso = car.get("ends_at")
    if isinstance(iso, str) and iso:
        try:
            return _dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _weighted_quantile(pairs, q):
    """pairs = [(value, weight)] sorted by value; the first value whose cumulative weight >= q."""
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= q * total:
            return v
    return pairs[-1][0]


# ---------------------------------------------------------------------------
# title features + comp index
# ---------------------------------------------------------------------------
def title_features(title: str) -> dict:
    s = _norm_title(title)
    miles = None
    m = _MILES_RE.search(s)
    if m:
        try:
            miles = float(m.group(1).replace(",", ""))
            if m.group(2):
                miles *= 1000
            if m.group(3) == "kilometer":
                miles *= 0.621
        except ValueError:
            miles = None
    manual = bool(_MANUAL_RE.search(s)) and "automatic" not in s
    words = _MILES_RE.sub(" ", s)
    tokens = frozenset(t for t in _TOKEN_RE.findall(words)
                       if len(t) > 1 and t not in STOP and not _YEAR_TOKEN_RE.fullmatch(t))
    return {"tokens": tokens, "miles": miles, "manual": manual, "project": "project" in s}


def build_index(comps: list) -> dict:
    """Index usable comps by canonical (make, model) and compute title-token idf over the pool."""
    by_key, df, n = {}, Counter(), 0
    for c in comps or []:
        price, ts, year = _num(c.get("price")), _num(c.get("sold_ts")), c.get("year")
        if not price or price <= 0 or ts is None or not isinstance(year, int):
            continue
        key = identity.comp_canonical(c)
        if not (key[0] and key[1]):
            continue
        f = title_features(c.get("title", ""))
        by_key.setdefault(key, []).append((c, f))
        df.update(f["tokens"])
        n += 1
    idf = {t: math.log(n / (1 + k)) for t, k in df.items()} if n else {}
    return {"by_key": by_key, "idf": idf, "n": n}


def _idf(index, token):
    v = index["idf"].get(token)
    return v if v is not None else math.log(max(index["n"], 1))


def comp_value(key: tuple, title: str, year: int, miles, *, index: dict, now: float,
               exclude_id=None):
    """Weighted value from same make+model sales before `now`. None with fewer than MIN_COMPS."""
    if not isinstance(year, int):
        return None
    f = title_features(title)
    mi = miles if _num(miles) is not None else f["miles"]
    now_year = _year_of(now)
    low_a = mi is not None and mi / max(1, now_year - year) < LOW_MPY
    out, known_miles = [], []
    for c, g in index["by_key"].get(tuple(key), ()):
        if exclude_id is not None and c.get("id") == exclude_id:
            continue
        if c["sold_ts"] >= now:
            continue
        dy = abs(c["year"] - year)
        if dy > YEAR_SPAN:
            continue
        union = f["tokens"] | g["tokens"]
        denom = sum(_idf(index, t) for t in union)
        sim = sum(_idf(index, t) for t in f["tokens"] & g["tokens"]) / denom if denom > 0 else 0.0
        w = math.exp(-dy / YEAR_DECAY) * math.exp(TITLE_SIM_WEIGHT * sim)
        w *= 1.0 if f["manual"] == g["manual"] else GEARBOX_MISMATCH
        w *= 1.0 if f["project"] == g["project"] else PROJECT_MISMATCH
        if mi is not None and g["miles"] is not None:
            # both mileages known: weigh by how close they are, not by a coarse class
            ratio = abs(math.log((mi + MILEAGE_SMOOTH) / (g["miles"] + MILEAGE_SMOOTH)))
            w *= math.exp(-MILEAGE_RATIO_DECAY * ratio)
        else:
            comp_age = max(1, _year_of(c["sold_ts"]) - c["year"])
            low_b = g["miles"] is not None and g["miles"] / comp_age < LOW_MPY
            w *= 1.0 if low_a == low_b else MILEAGE_CLASS_MISMATCH
        out.append((math.log(c["price"]), w))
        if g["miles"] is not None:
            known_miles.append(g["miles"])
    if len(out) < MIN_COMPS:
        return None
    out.sort()
    total = sum(w for _, w in out)
    ess = total * total / sum(w * w for _, w in out)
    return {"mid": math.exp(_weighted_quantile(out, 0.5)),
            "p25": math.exp(_weighted_quantile(out, 0.25)),
            "p75": math.exp(_weighted_quantile(out, 0.75)),
            "ess": round(ess, 2), "n": len(out),
            "comp_miles_median": (statistics.median(known_miles)
                                  if len(known_miles) >= MIN_KNOWN_COMP_MILES else None)}


def mileage_band(miles, year, now_year: int) -> str:
    if _num(miles) is None or not isinstance(year, int):
        return "unknown"
    mpy = miles / max(1, now_year - year)
    if mpy < 3000:
        return "lt3k"
    if mpy < 7500:
        return "3k-7.5k"
    if mpy < 12000:
        return "7.5k-12k"
    if mpy < 18000:
        return "12k-18k"
    return "18k+"


def close_features(*, bid, value, p25, p75, hours, no_reserve, watchers, comments, impute) -> list:
    g = max(GAP_CLAMP[0], min(GAP_CLAMP[1], math.log(value / bid)))
    h = hours / 24.0
    nr = 1.0 if no_reserve else 0.0
    if _num(watchers) is not None:
        w, w_missing = math.log1p(watchers), 0.0
    else:
        w, w_missing = float(impute["watchers_log"]), 1.0
    c = math.log1p(comments) if _num(comments) is not None else float(impute["comments_log"])
    spread = math.log(p75 / p25) if p25 and p75 else 0.0
    return [1.0, g, g * g, h, g * h, nr, nr * g, w, w * g, w_missing, math.log(bid), c, spread]


def predict_close(bid, feats, coefs) -> float:
    """Likely closing price. Never below the standing bid."""
    return max(float(bid), bid * math.exp(sum(a * b for a, b in zip(coefs, feats))))


# ---------------------------------------------------------------------------
# quality check
# ---------------------------------------------------------------------------
def is_not_a_car(car: dict) -> bool:
    return bool(_NOT_A_CAR_RE.search(_norm_title(car.get("title", ""))))


def _known_miles(car):
    d = car.get("details") or {}
    if d.get("tmu"):
        return None
    return _num(d.get("miles"))


def exclusions(car: dict, val) -> list:
    out = []
    bid = car.get("bid") or {}
    if bid.get("currency") != "USD":
        out.append("non_usd")
    if not (_num(bid.get("amount")) and bid["amount"] > 0):
        out.append("no_bid")
    cmake, cmodel = identity.car_canonical(car)
    if (identity.is_low_confidence(car.get("vehicle_identity")) or not (cmake and cmodel)
            or not isinstance(car.get("year"), int)):
        out.append("identity")
    if is_not_a_car(car):
        out.append("not_a_car")
    d = car.get("details") or {}
    title = _html.unescape(car.get("title") or "")
    if set(d.get("condition") or []) & RISK_FLAGS or any(rx.search(title) for rx in _TITLE_RISK):
        out.append("condition_risk")
    if d.get("tmu"):
        out.append("tmu")
    if val is None or val["n"] < MIN_COMPS or val["ess"] < MIN_EFFECTIVE_SALES:
        out.append("too_few_sales")
    elif val["p75"] / val["p25"] >= MAX_SPREAD:
        out.append("wide_spread")
    return out


# ---------------------------------------------------------------------------
# the pick block
# ---------------------------------------------------------------------------
def _short_miles(m):
    return f"{round(m / 1000):,}k miles" if m >= 1000 else f"{int(m)} miles"


def _reasons(car, val, band, title_f):
    out = []
    if val is not None:
        out.append(f"{val['n']} similar sales")
    miles = _known_miles(car)
    if miles is None:
        miles = title_f["miles"]
    if miles is not None:
        out.append(_short_miles(miles))
        comp_med = val.get("comp_miles_median") if val else None
        if band == "lt3k" and comp_med is not None and miles <= comp_med:
            out.append("Low miles for its age")
    w = _num((car.get("engagement") or {}).get("watchers"))
    if w is not None:
        out.append(f"{int(w):,} watchers")
    if title_f["manual"]:
        out.append("Manual")
    return out


def _empty(model, excluded):
    return {"model_version": model.get("model_version"), "eligible": False, "excluded": excluded,
            "rank": None, "score": None, "gap": None, "sale_rate": None, "value": None, "value_low": None, "value_high": None,
            "n_sales": None, "effective_sales": None, "mileage_band": None,
            "likely_close": None, "ceiling": None, "less_proven": None, "reasons": []}


def sale_rate_for(model: dict, *, no_reserve: bool, gap: float) -> float:
    """The measured share of picks like this that sold at all. Reserve rates fall as the gap grows,
    so the reserve rate may be a list of {min_gap, rate} bands (or one flat number)."""
    sr = model["sale_rate"]
    if no_reserve:
        return float(sr["no_reserve"])
    r = sr["reserve"]
    if isinstance(r, list):
        rate = r[0]["rate"]
        for band in r:
            if gap >= band["min_gap"]:
                rate = band["rate"]
        return float(rate)
    return float(r)


def evaluate(car: dict, *, index: dict, model: dict, now: float) -> dict:
    ends = _ends_ts(car)
    hours = (ends - now) / 3600.0 if ends is not None else None
    if hours is None or not (0 < hours <= model["window_hours"]):
        return {"model_version": model.get("model_version"), "eligible": False,
                "excluded": ["not_closing_within_48h"]}

    title = car.get("title", "")
    title_f = title_features(title)
    year = car.get("year")
    miles = _known_miles(car)
    key = identity.car_canonical(car)
    val = None
    if key[0] and key[1] and isinstance(year, int):
        val = comp_value(key, title, year, miles, index=index, now=now, exclude_id=car.get("id"))
    excluded = exclusions(car, val)
    if set(excluded) & UNTRUSTED:
        return _empty(model, excluded)        # an ambiguous identity or price never gets a value
    if val is None:
        return dict(_empty(model, excluded), reasons=_reasons(car, None, "unknown", title_f))

    band = mileage_band(miles if miles is not None else title_f["miles"], year, _year_of(now))
    adj = math.exp(float(model["mileage_adjust"].get(band, 0.0)))
    value, lo, hi = val["mid"] * adj, val["p25"] * adj, val["p75"] * adj
    block = dict(_empty(model, excluded), value=int(round(value)), value_low=int(round(lo)),
                 value_high=int(round(hi)), n_sales=val["n"], effective_sales=val["ess"],
                 mileage_band=band, ceiling=int(round(CEILING_FRACTION * value)),
                 less_proven=value < LESS_PROVEN_BELOW,
                 reasons=_reasons(car, val, band, title_f))

    bid = _num((car.get("bid") or {}).get("amount"))
    if bid and bid > 0:
        e = car.get("engagement") or {}
        feats = close_features(bid=bid, value=value, p25=lo, p75=hi, hours=hours,
                               no_reserve=(car.get("flags") or {}).get("no_reserve"),
                               watchers=e.get("watchers"), comments=e.get("comments"),
                               impute=model["impute"])
        close = predict_close(bid, feats, model["coefs"])
        nr = bool((car.get("flags") or {}).get("no_reserve"))
        gap = 1 - close / value
        rate = sale_rate_for(model, no_reserve=nr, gap=gap)
        block["likely_close"] = int(round(close))
        block["gap"] = round(gap, 4)
        block["sale_rate"] = rate
        block["score"] = round(gap * rate, 4)
        if block["score"] < model["score_floor"]:
            block["excluded"] = excluded + ["score_below_floor"]
    block["eligible"] = not block["excluded"] and block["score"] is not None
    return block


def assign_ranks(cars: list) -> int:
    """Rank eligible picks board-wide: best score first, then soonest to close, then id."""
    eligible = [c for c in cars if (c.get("pick") or {}).get("eligible")]
    eligible.sort(key=lambda c: (-c["pick"]["score"], c.get("ends_at") or "", str(c.get("id"))))
    for c in cars:
        if c.get("pick") is not None and "rank" in c["pick"]:
            c["pick"]["rank"] = None
    for i, c in enumerate(eligible, 1):
        c["pick"]["rank"] = i
    return len(eligible)


def load_model(path: str):
    """The fitted model, or None when the file is missing or malformed (picks are then skipped)."""
    try:
        with open(path, encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(m, dict) or any(k not in m for k in MODEL_FIELDS):
        return None
    if not (isinstance(m["coefs"], list) and len(m["coefs"]) == N_FEATURES
            and all(_num(x) is not None for x in m["coefs"])):
        return None
    if not all(isinstance(m[k], dict) for k in ("mileage_adjust", "impute", "sale_rate")):
        return None
    if _num(m["window_hours"]) is None or _num(m["score_floor"]) is None:
        return None
    if any(_num(m["impute"].get(k)) is None for k in ("watchers_log", "comments_log")):
        return None
    if any(_num(v) is None for v in m["mileage_adjust"].values()):
        return None
    sr = m["sale_rate"]
    if _num(sr.get("no_reserve")) is None:
        return None
    r = sr.get("reserve")
    if isinstance(r, list):
        if not r or not all(isinstance(b, dict) and _num(b.get("min_gap")) is not None
                            and _num(b.get("rate")) is not None for b in r):
            return None
    elif _num(r) is None:
        return None
    return m
