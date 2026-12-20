# Top Picks: the top 1% of the live board, on a phone

Status: approved by the owner on 2026-12-20 ("Build it").

## Intent

The owner wants to find the best cars on Bring a Trailer at any price: a car that should
close well under what similar cars sold for, and that is a good example. Done means: the
owner opens a page on a phone and scrolls a short list of the cars worth a look today.

## What we know (backtest of 2026-12-16)

We joined 172 daily snapshots from git history to the sold prices in `data/comps.json`.
On the latest 57 days (5,261 sales), the share of cars that closed 15% or more under
recent comparable sales was:

| Selection | Share |
|---|---|
| All cars | 38% |
| No-reserve cars | 48% |
| Daily top 10 by today's Opportunity Score | 50% |
| Daily top 10 by the new ranking, with a quality check | 57-68% |

The current score mostly picks no-reserve cars. Bids climb late: the median car sold for
45% more than its bid in the last 6 hours.

## Goals

- A separate page, `web/picks.html`, made for a phone. About 12 cars (the top 1% of the
  board). Never pad the list with weak cars.
- Each card shows: photo, title, reserve or no reserve, a live countdown, the bid and when
  we saw it, the likely closing price, the recent sales value and how many sales, a
  "15% under" ceiling before fees, a short reason line, and a link to BaT.
- A short "How picks are chosen" note with the measured hit rate. The numbers come from the
  model file, never typed into the page.
- A link from the map to the page.

## Non-goals

- No change to the map, its scores, or the existing `value` / `opportunity` blocks.
- No AI reading of listings (needs a server and a key; later).
- No claim about long-term appreciation. Our sales data starts in June 2026.
- No alerts or notifications.

## Anti-goals (a failure even if it works)

- A list that shows a cheap early bid as a low price.
- A reserve car shown as cheap. Reserve cars say "may not sell".
- Motorcycles, parts, signs or go-karts in a list of cars.
- Words the project bans: "undervalued", "overpriced", "buy", "don't buy",
  "guaranteed bargain".
- A missing value shown as zero.

## Constraints

From `CLAUDE.md`: dependency-free Python, static no-build frontend, pure JS modules tested
with Node, additive JSON, no live network in tests, no manual edits to generated data,
deterministic output.

## Approaches considered

1. **Re-sort by today's Opportunity Score.** Cheap, but the backtest shows it barely beats
   picking no-reserve cars. Rejected.
2. **New ranking in the scraper (chosen).** Value each car from similar sold cars, predict
   its closing price, rank on the predicted gap, and drop risky cars. Measured at 57-68%.
3. **AI reads each listing.** Could judge condition better, but needs a server and an API
   key. Later, on top of approach 2.

## Design

**Scraper (`scraper/picks.py`).** For each live car closing within 48 hours:

1. *Value.* A weighted median of same make+model sales before now. A comp weighs more when
   its year is close, its title words match, its gearbox matches, and both are or are not
   projects. Low-mileage comps match low-mileage cars.
2. *Mileage fix.* Titles only name mileage when it is low, so high-mileage cars looked cheap.
   A per-band adjustment, fitted on sold outcomes, corrects the value for miles per year.
3. *Likely close.* A small linear model in log space: from the bid, the gap to the value,
   hours left, reserve, watchers and comments.
4. *Quality check.* Exclude: non-USD, low-confidence identity, not a car, risky condition
   (project, salvage, replica, tribute, kit car, engine swap, modified, restomod), true
   mileage unknown, too few similar sales, or a wide price spread.
5. *Rank.* Score = predicted gap = 1 - likely close / value. A floor keeps weak cars out.
   Rank the eligible cars board-wide.

Each live car gets an additive `pick` block. The model's numbers live in
`scraper/picks_model.json`, made by `tools/fit_picks.py`. That tool also runs the
backtest, with the same code, on a time split, and stores the results in the file.

**Page (`web/picks.html`, `web/picks.js`).** Loads the snapshot and the model file. Shows
eligible cars in rank order that have not ended, up to 12. Cars valued under $10,000 carry a
"less proven" note. Same theme as the map. Works with reduced motion.

## Left to the builder

The exact weights, thresholds, floor and window, chosen by backtest. The non-car word list.
Card layout details within the theme.
