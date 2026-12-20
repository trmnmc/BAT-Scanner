// Top Picks page logic (web/picks.js). Node's test runner, no dependencies.
const test = require("node:test");
const assert = require("node:assert/strict");
const P = require("./picks.js");

const NOW = Date.parse("2026-12-20T12:00:00Z");
const H = 3600 * 1000;

function auction(id, { rank = 1, eligible = true, endsIn = 5 * H, noReserve = true, pick = {} } = {}) {
  return {
    id, title: `2004 Toyota Tacoma SR5 Xtracab V6 4&#215;4 5-Speed #${id}`,
    listing_url: `https://bringatrailer.com/listing/x-${id}/`,
    thumbnail_url: "https://bringatrailer.com/wp-content/uploads/x.jpg",
    ends_at: new Date(NOW + endsIn).toISOString(),
    bid: { amount: 6800, currency: "USD" },
    flags: { no_reserve: noReserve },
    pick: Object.assign({
      eligible, rank: eligible ? rank : null, score: 0.33, gap: 0.33, value: 19512, value_low: 17000,
      value_high: 22000, n_sales: 94, likely_close: 13099, ceiling: 16585, less_proven: false,
      reasons: ["94 similar sales", "119k miles", "729 watchers", "Manual"],
    }, pick),
  };
}

test("selectPicks keeps eligible, unexpired cars in rank order", () => {
  const list = [
    auction(1, { rank: 3 }), auction(2, { rank: 1 }), auction(3, { eligible: false }),
    auction(4, { rank: 2, endsIn: -60 * 1000 }), auction(5, { rank: 4 }),
    { id: 6, title: "no pick block" },
  ];
  assert.deepEqual(P.selectPicks(list, NOW, 12).map((a) => a.id), [2, 1, 5]);
  assert.deepEqual(P.selectPicks(list, NOW, 2).map((a) => a.id), [2, 1]);
  assert.deepEqual(P.selectPicks([], NOW, 12), []);
  assert.deepEqual(P.selectPicks(null, NOW, 12), []);
});

test("countdown reads like a clock and says Ended", () => {
  assert.equal(P.countdown(NOW + 45 * 60 * 1000, NOW), "45m");
  assert.equal(P.countdown(NOW + 3 * H + 12 * 60 * 1000, NOW), "3h 12m");
  assert.equal(P.countdown(NOW + 28 * H, NOW), "1d 4h");
  assert.equal(P.countdown(NOW - 1, NOW), "Ended");
  assert.equal(P.countdown(NaN, NOW), null);
});

test("money formats real numbers and keeps missing as null", () => {
  assert.equal(P.money(15500, "USD"), "$15,500");
  assert.equal(P.money(0, "USD"), "$0");
  assert.equal(P.money(null, "USD"), null);
  assert.equal(P.money(undefined, "USD"), null);
  assert.equal(P.approxMoney(25299), "~$25,300");
  assert.equal(P.approxMoney(null), null);
});

test("cardModel decodes titles and keeps missing values null", () => {
  const c = P.cardModel(auction(1, { pick: { likely_close: null, n_sales: null } }), NOW);
  assert.match(c.title, /4×4 5-Speed/);
  assert.equal(c.likelyClose, null);
  assert.equal(c.nSales, null);
  assert.equal(c.bid, "$6,800");
  assert.equal(c.value, "~$19,500");
  assert.equal(c.ceiling, "~$16,600");
  assert.equal(c.gapPct, 33);
  assert.equal(c.url, "https://bringatrailer.com/listing/x-1/");
  assert.deepEqual(c.reasons, ["94 similar sales", "119k miles", "729 watchers", "Manual"]);
  const noThumb = auction(2); noThumb.thumbnail_url = null;
  assert.equal(P.cardModel(noThumb, NOW).thumb, null);
});

test("the card's percentage is the likely-close gap, not the ranking score", () => {
  // a reserve pick: gap 44%, ranking score = gap x sale rate 0.616 = 27%
  const c = P.cardModel(auction(1, { noReserve: false, pick: { gap: 0.4414, score: 0.2719 } }), NOW);
  assert.equal(c.gapPct, 44);
  assert.equal(P.cardModel(auction(2, { pick: { gap: null } }), NOW).gapPct, null);
});

test("reserve cards say the likely close holds only if the car sells", () => {
  const nr = P.cardModel(auction(1, { noReserve: true, pick: { gap: 0.25 } }), NOW);
  assert.equal(nr.likelyLabel, "Likely close");
  assert.equal(nr.gapLine, "Likely close 25% under similar sales");
  assert.equal(nr.gapNeutral, false);
  const r = P.cardModel(auction(2, { noReserve: false, pick: { gap: 0.44 } }), NOW);
  assert.equal(r.likelyLabel, "Likely close if it sells");
  assert.equal(r.gapLine, "If it sells, likely close 44% under similar sales");
  assert.equal(r.gapNeutral, true);
  assert.equal(P.cardModel(auction(3, { pick: { gap: null } }), NOW).gapLine, null);
});

test("reserve cars say they may not sell", () => {
  assert.equal(P.cardModel(auction(1, { noReserve: true }), NOW).reserveLabel, "No reserve");
  assert.equal(P.cardModel(auction(1, { noReserve: false }), NOW).reserveLabel, "Reserve: may not sell");
});

test("decodeEntities handles BaT's numeric and named entities", () => {
  assert.equal(P.decodeEntities("Hess &#038; Eisenhardt 28&#8242;"), "Hess & Eisenhardt 28′");
  assert.equal(P.decodeEntities("A &amp; B &quot;C&quot; &#x2013; D"), 'A & B "C" – D');
  assert.equal(P.decodeEntities(null), "");
});

test("methodNote states the measured hit rate, or nothing", () => {
  assert.equal(P.methodNote(null), null);
  assert.equal(P.methodNote({ backtest: {} }), null);
  const note = P.methodNote({ backtest: {
    test_snapshots: 70, test_dates: 67, picks: { hit_rate: 0.532, over_value_rate: 0.12, per_day: 6.1 },
    baselines: { all_cars: { hit_rate: 0.28 }, opportunity_score_top: { hit_rate: 0.49 } },
    by_reserve: { reserve: { no_outcome_rate: 0.45 } } } });
  assert.match(note, /67 past days/);
  assert.match(note, /53% of picks sold at or under the 15%-under price/);
  assert.match(note, /all cars: 28%/);
  assert.match(note, /Opportunity Score list: 49%/);
  assert.match(note, /45% of reserve picks did not sell/);
  assert.match(note, /Of the picks that sold, 12% sold above similar sales/);
  const bare = P.methodNote({ backtest: { test_snapshots: 5, picks: { hit_rate: 0.5 } } });
  assert.match(bare, /5 past days/);
  assert.ok(!/Opportunity|reserve|above/.test(bare), bare);
});

test("ageLabel says how old the bids are", () => {
  assert.equal(P.ageLabel(NOW - 5 * 60 * 1000, NOW), "5m ago");
  assert.equal(P.ageLabel(NOW - 3 * H, NOW), "3h ago");
  assert.equal(P.ageLabel(NOW - 30 * H, NOW), "1d ago");
  assert.equal(P.ageLabel(NaN, NOW), null);
});

test("no banned words in anything the page shows", () => {
  const banned = ["undervalued", "overpriced", "buy", "bargain", "guaranteed", "steal", "deal"];
  const texts = [];
  for (const a of [auction(1), auction(2, { noReserve: false, pick: { less_proven: true } })]) {
    const c = P.cardModel(a, NOW);
    for (const v of Object.values(c)) if (typeof v === "string") texts.push(v);
    texts.push(...c.reasons);
  }
  texts.push(P.methodNote({ backtest: { test_snapshots: 5, picks: { hit_rate: 0.5, over_value_rate: 0.2 } } }));
  texts.push(...Object.values(P.COPY));
  for (const t of texts) for (const w of banned) assert.ok(!t.toLowerCase().includes(w), `"${t}" contains "${w}"`);
});

test("checkInvariants passes good picks and names broken ones", () => {
  assert.deepEqual(P.checkInvariants([auction(1, { rank: 1 }), auction(2, { rank: 2 }), auction(3, { eligible: false }), { id: 4 }]), []);
  const bad = [
    auction(1, { eligible: false, pick: { rank: 4 } }),
    auction(2, { rank: 1, pick: { value: null } }),
    auction(3, { rank: 1 }),
    auction(5, { rank: 2, pick: { score: null } }),
  ];
  const problems = P.checkInvariants(bad);
  assert.equal(problems.length, 4, problems.join(" | "));
  assert.ok(problems.some((p) => /not eligible/.test(p)));
  assert.ok(problems.some((p) => /duplicate rank 1/.test(p)));
});
