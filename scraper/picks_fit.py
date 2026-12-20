"""scraper/picks_fit.py — pure fitting and scoring helpers for the Top Picks model.

Used by tools/fit_picks.py (which walks the snapshots in git history). Kept here, without I/O, so
the math is unit-tested. Standard library only.
"""

from __future__ import annotations

import statistics

from .picks import CEILING_FRACTION, MILEAGE_BANDS


def _solve(a, b):
    """Solve a·x = b by Gaussian elimination with partial pivoting (a is small and square)."""
    n = len(b)
    m = [list(row) + [b[i]] for i, row in enumerate(a)]
    for i in range(n):
        p = max(range(i, n), key=lambda k: abs(m[k][i]))
        m[i], m[p] = m[p], m[i]
        if abs(m[i][i]) < 1e-12:
            raise ValueError("singular system: a feature has no variation")
        for k in range(n):
            if k != i:
                f = m[k][i] / m[i][i]
                m[k] = [u - f * v for u, v in zip(m[k], m[i])]
    return [m[i][n] / m[i][i] for i in range(n)]


def fit_close_model(rows, ridge=1e-3):
    """Ridge least squares of row["y"] on row["x"] (x[0] is the intercept, which is not shrunk).
    The penalty is ridge * len(rows) on every slope."""
    p = len(rows[0]["x"])
    n = len(rows)
    a = [[0.0] * p for _ in range(p)]
    b = [0.0] * p
    for r in rows:
        x, y = r["x"], r["y"]
        for i in range(p):
            b[i] += x[i] * y
            xi = x[i]
            row = a[i]
            for j in range(p):
                row[j] += xi * x[j]
    for i in range(1, p):
        a[i][i] += ridge * n
    return _solve(a, b)


ORDERED_BANDS = ("lt3k", "3k-7.5k", "7.5k-12k", "12k-18k", "18k+")


def fit_mileage_adjust(rows, min_rows=30):
    """Per mileage band: median(resid in band) - median(all resid).

    A band with fewer than min_rows rows inherits the band below it (a car driven 20k miles a
    year should not get a smaller correction than one driven 15k just because few exist).
    "unknown" has no band below, so a thin "unknown" gets 0."""
    out = {b: 0.0 for b in MILEAGE_BANDS}
    if not rows:
        return out
    centre = statistics.median(r["resid"] for r in rows)
    prev = 0.0
    for band in MILEAGE_BANDS:
        vals = [r["resid"] for r in rows if r["band"] == band]
        if len(vals) >= min_rows:
            out[band] = round(statistics.median(vals) - centre, 4)
        elif band in ORDERED_BANDS:
            out[band] = prev
        if band in ORDERED_BANDS:
            prev = out[band]
    return out


def fit_sale_rates(rows, gap_edges=(0.25, 0.35, 0.5), min_rows=30):
    """Share of rows that sold. No-reserve: one rate. Reserve: one rate per gap band, because a reserve
    car far under its value is less likely to meet its reserve. A thin band inherits the band below;
    a thin first band (or group) gets the overall rate."""
    def rate(rs):
        return round(sum(1 for r in rs if r.get("sold") is not None) / len(rs), 3) if rs else 1.0
    overall = rate(rows)
    nr = [r for r in rows if r.get("nr")]
    res = [r for r in rows if not r.get("nr")]
    out = {"no_reserve": rate(nr) if len(nr) >= min_rows else overall, "reserve": []}
    prev = rate(res) if len(res) >= min_rows else overall
    edges = (0.0,) + tuple(gap_edges)
    for i, lo in enumerate(edges):
        hi = edges[i + 1] if i + 1 < len(edges) else float("inf")
        band = [r for r in res if lo <= r["gap"] < hi]
        prev = rate(band) if len(band) >= min_rows else prev
        out["reserve"].append({"min_gap": lo, "rate": prev})
    return out


def first_per_car(picks):
    """Each car once, at its earliest pick (a car can be picked on two days in a row)."""
    seen, out = set(), []
    for r in sorted(picks, key=lambda r: r["day"]):
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(r)
    return out


def choose_floor(rows, floors, n, min_per_day):
    """The floor with the best per-car hit rate among those giving at least min_per_day picks a day
    (the lowest floor if none does). Ties go to the lower floor."""
    days = len({r["day"] for r in rows}) or 1
    best, best_hit = floors[0], None
    for f in floors:
        picks = daily_top(rows, n, f)
        if len(picks) / days < min_per_day:
            continue
        hit = summarize(first_per_car(picks))["hit_rate"] or 0.0
        if best_hit is None or hit > best_hit:
            best, best_hit = f, hit
    return best


def daily_top(rows, n, floor):
    """Per day: the n best-scored eligible rows with score >= floor."""
    by_day = {}
    for r in rows:
        if r.get("eligible") and r.get("score") is not None and r["score"] >= floor:
            by_day.setdefault(r["day"], []).append(r)
    out = []
    for day in sorted(by_day):
        out.extend(sorted(by_day[day], key=lambda r: -r["score"])[:n])
    return out


def summarize(picks):
    """Outcome rates for picks with "sold" (None = no sale found) and "value".

    hit_rate counts a pick with no sale as a miss: the owner could not get that car."""
    known = [r for r in picks if r.get("sold") is not None]
    hits = sum(1 for r in known if r["sold"] <= CEILING_FRACTION * r["value"])
    over = sum(1 for r in known if r["sold"] > r["value"])
    return {
        "picks": len(picks),
        "with_outcome": len(known),
        "hit_rate": hits / len(picks) if picks else None,
        "hit_rate_when_sold": hits / len(known) if known else None,
        "over_value_rate": over / len(known) if known else None,
        "no_outcome_rate": (len(picks) - len(known)) / len(picks) if picks else None,
    }
