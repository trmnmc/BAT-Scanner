// web/picks.js — pure Top Picks page logic, shared by the browser and Node tests.
//
// Reads the additive `pick` block the scraper writes on each live car (scraper/picks.py) and turns
// it into what a card shows. It computes NO scores: the ranking, value, likely close and ceiling all
// come from the snapshot. Missing values stay null (never shown as 0). Same IIFE + CommonJS pattern
// as web/badges.js.
(function (global) {
  "use strict";

  var DEFAULT_LIMIT = 12;
  var SYMBOLS = { USD: "$", CAD: "$", AUD: "$", EUR: "€", GBP: "£" };

  // All fixed copy in one place, so the banned-words test can read every word the page shows.
  var COPY = {
    noReserve: "No reserve",
    reserve: "Reserve: may not sell",
    lessProven: "Under $10k: less proven",
    empty: "No strong picks right now. The list fills again after the next data refresh.",
    unavailable: "Picks are not in this data yet. They appear after the next data refresh.",
    loadError: "Could not load the auction data. Check the connection and reload.",
    disclaimer: "A starting point for your own research, not advice. Check each listing before you bid.",
  };

  function num(v) { return (typeof v === "number" && isFinite(v)) ? v : null; }

  function money(amount, currency) {
    var a = num(amount);
    if (a == null) return null;
    var sym = SYMBOLS[currency || "USD"];
    var s = Math.round(a).toLocaleString("en-US");
    return sym != null ? sym + s : s + " " + currency;
  }

  // "~$25,300": a rounded estimate, never presented as an exact price.
  function approxMoney(amount, currency) {
    var a = num(amount);
    if (a == null) return null;
    return "~" + money(a >= 1000 ? Math.round(a / 100) * 100 : a, currency);
  }

  var NAMED = { amp: "&", quot: '"', apos: "'", lt: "<", gt: ">", nbsp: " " };
  function decodeEntities(s) {
    if (s == null) return "";
    return String(s).replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, function (m, e) {
      if (e[0] === "#") {
        var code = e[1] === "x" || e[1] === "X" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
        return isFinite(code) ? String.fromCodePoint(code) : m;
      }
      var v = NAMED[e.toLowerCase()];
      return v != null ? v : m;
    });
  }

  function endsMs(a) {
    var t = a && a.ends_at ? Date.parse(a.ends_at) : NaN;
    return isFinite(t) ? t : null;
  }

  // Eligible, ranked, not yet ended — in rank order, at most `limit`. Never padded.
  function selectPicks(auctions, nowMs, limit) {
    if (!Array.isArray(auctions)) return [];
    var n = num(limit) != null ? limit : DEFAULT_LIMIT;
    return auctions
      .filter(function (a) {
        var p = a && a.pick;
        var e = endsMs(a);
        return p && p.eligible === true && num(p.rank) != null && e != null && e > nowMs;
      })
      .sort(function (x, y) { return x.pick.rank - y.pick.rank; })
      .slice(0, n);
  }

  function countdown(endMs, nowMs) {
    if (num(endMs) == null || num(nowMs) == null) return null;
    var s = Math.floor((endMs - nowMs) / 1000);
    if (s <= 0) return "Ended";
    var d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
    if (d > 0) return d + "d " + h + "h";
    if (h > 0) return h + "h " + m + "m";
    return Math.max(1, m) + "m";
  }

  function ageLabel(thenMs, nowMs) {
    if (num(thenMs) == null || num(nowMs) == null) return null;
    var m = Math.max(0, Math.floor((nowMs - thenMs) / 60000));
    if (m < 60) return m + "m ago";
    if (m < 1440) return Math.floor(m / 60) + "h ago";
    return Math.floor(m / 1440) + "d ago";
  }

  function cardModel(a, nowMs) {
    var p = (a && a.pick) || {};
    var bid = (a && a.bid) || {};
    var cur = bid.currency || "USD";
    var noReserve = !!(a && a.flags && a.flags.no_reserve);
    var gap = num(p.gap);
    var gapPct = gap == null ? null : Math.round(gap * 100);   // the likely-close gap, not the rank score
    return {
      id: a ? a.id : null,
      rank: num(p.rank),
      title: decodeEntities(a && a.title),
      url: (a && a.listing_url) || null,
      thumb: (a && a.thumbnail_url) || null,
      endsMs: endsMs(a),
      noReserve: noReserve,
      reserveLabel: noReserve ? COPY.noReserve : COPY.reserve,
      bid: money(bid.amount, cur),
      likelyClose: approxMoney(p.likely_close, cur),
      value: approxMoney(p.value, cur),
      nSales: num(p.n_sales),
      ceiling: approxMoney(p.ceiling, cur),
      gapPct: gapPct,
      // a reserve car's likely close is what it should bring IF it meets its reserve
      likelyLabel: noReserve ? "Likely close" : "Likely close if it sells",
      gapLine: gapPct == null ? null : (noReserve ? "Likely close " : "If it sells, likely close ") +
        gapPct + "% under similar sales",
      gapNeutral: !noReserve,
      lessProven: p.less_proven === true,
      reasons: Array.isArray(p.reasons) ? p.reasons.filter(function (r) { return typeof r === "string"; }) : [],
    };
  }

  function pct(x) { return Math.round(x * 100) + "%"; }

  // The measured hit rate in plain words, from the model file's backtest. Null when absent.
  function methodNote(model) {
    var bt = model && model.backtest;
    var p = bt && bt.picks;
    if (!p || num(p.hit_rate) == null) return null;
    var days = num(bt.test_dates) != null ? num(bt.test_dates) : num(bt.test_snapshots);
    var b = bt.baselines || {};
    var base = b.all_cars && num(b.all_cars.hit_rate);
    var opp = b.opportunity_score_top && num(b.opportunity_score_top.hit_rate);
    var resNoSale = bt.by_reserve && bt.by_reserve.reserve && num(bt.by_reserve.reserve.no_outcome_rate);
    var s = "In a test on " + (days != null ? days + " past days" : "past days") + ", " + pct(p.hit_rate) +
      " of picks sold at or under the 15%-under price";
    var cmp = [];
    if (base != null) cmp.push("all cars: " + pct(base));
    if (opp != null) cmp.push("the map's Opportunity Score list: " + pct(opp));
    s += cmp.length ? " (" + cmp.join("; ") + ")." : ".";
    if (resNoSale != null) s += " " + pct(resNoSale) + " of reserve picks did not sell.";
    if (num(p.over_value_rate) != null) s += " Of the picks that sold, " + pct(p.over_value_rate) + " sold above similar sales.";
    return s;
  }

  // Snapshot invariants for tools/verify_snapshot.js: a ranked car is eligible, an eligible car has a
  // real value/score/likely close and a rank, and no two cars share a rank. Returns problem strings.
  function checkInvariants(auctions) {
    var problems = [], seen = {};
    (auctions || []).forEach(function (a) {
      var p = a && a.pick;
      if (!p) return;
      var id = a.id;
      if (p.rank != null && p.eligible !== true) problems.push("car " + id + " has rank " + p.rank + " but is not eligible");
      if (p.eligible === true) {
        ["value", "score", "likely_close", "rank"].forEach(function (k) {
          if (num(p[k]) == null) problems.push("eligible car " + id + " has no " + k);
        });
      }
      if (num(p.rank) != null) {
        if (seen[p.rank]) problems.push("duplicate rank " + p.rank + " (cars " + seen[p.rank] + ", " + id + ")");
        else seen[p.rank] = id;
      }
    });
    return problems;
  }

  var api = {
    DEFAULT_LIMIT: DEFAULT_LIMIT,
    COPY: COPY,
    money: money,
    approxMoney: approxMoney,
    decodeEntities: decodeEntities,
    selectPicks: selectPicks,
    countdown: countdown,
    ageLabel: ageLabel,
    cardModel: cardModel,
    methodNote: methodNote,
    checkInvariants: checkInvariants,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;  // node tests
  global.BATPicks = api;                                                      // browser
})(typeof window !== "undefined" ? window : globalThis);
