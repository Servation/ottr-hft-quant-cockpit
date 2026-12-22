# OTTR design

How OTTR works and why. Usage and operations live in [`ottr/README.md`](../ottr/README.md).

## The idea

Three models analyze the market independently. A chair model decides, and sizes the
BUYs it decides on. Deterministic code does everything that has a right answer: risk
limits, execution, accounting, tax and vote counting. Size is the judgment in between:
the chair chooses each BUY's weight inside code's caps, and a code-sized shadow book takes
the same decisions so the two can be compared (see [Who sizes](#who-sizes)).

OTTR is a paper desk for US markets: 16 core ETFs across stocks, bonds and cash,
commodities and real estate, plus up to six single stocks that a code screener picks
weekly, with a $10,000 book. It began as a crypto desk on Kraken; that book was archived
at the cutover rather than converted, because its positions, precision and fee model
don't map onto equities.

The version before that ran on a weak local model whose tool calls were unreliable, so
much of its code existed only to compensate. Strong models return reliable structured
JSON, so OTTR gives them one job, judgment, and keeps them away from anything that moves
money.

## Principles

1. **Models judge, code acts.** Models return schema-validated JSON. No model output can
   name a dollar amount or share count, call a tool that changes anything, or add a
   symbol. The chair may give a council BUY a weight (the % of equity the position should
   be); code clamps it to every cap and limit and fills it, so a model chooses a size but
   never gets past a limit. The one model
   that calls tools at all is /ask's in chat, and its tools are read-only lookups (fixed
   GETs on the API, sent without its key). A meeting it proposes is only a field of its
   answer: the owner presses a button, and code's limits decide.
2. **Independence, then synthesis.** Analysts see one shared market packet and never see
   each other. The chair sees their reports anonymized as A/B/C.
3. **Fail closed.** No quorum, a failed chair and fallback chair, stale or insane market data, an unknown
   earnings date or corporate action, or a failed check all mean no trade, and the reason
   is recorded.
4. **Unknown is never zero.** A missing price, volatility or indicator stays `None`.
   Sizing treats unknown volatility as high volatility; a holding without a price makes
   equity unknown, not lower.
5. **Reductions are never blocked.** Limits stop risk going up, never down: a SELL needs
   only a position and a quote.
6. **Everything is recorded.** Every packet, raw reply, decision, gate verdict, fill,
   corporate action and screen goes to SQLite, so any trade traces back to its inputs.
7. **Paper only.** OTTR reads Alpaca's market data and never sends it an order. The
   broker is simulated behind a seam a live adapter could replace.

## Architecture

```
ottr/src/ottr/
  config.py        typed config (config.toml + env + ottr/.env), validated at load
  clock.py         an injectable clock: nothing reads the time inline
  market/          Alpaca client (quotes, SIP daily bars, assets, calendar, corporate actions),
                   the NYSE calendar and session model, quote sanity checks, marks, the
                   MarketData service, indicators, the council packet, benchmarks
  events/          FRED macro series, Alpha Vantage earnings dates, SEC lists and company
                   profiles, corporate actions: fetched, sanity-checked, stored, read fail-closed
  universe/        membership (core ETFs from config, satellites from the DB), the weekly
                   stock screener: measures and score, membership rules, the run
  council/         model adapters (Claude API; codex exec, agy over stdin), schemas, Council,
                   the scorecard (each analyst's and the chair's calls graded, by model)
  risk/            gate (pre-trade checks and sizing), monitor (stops, trims, breaker,
                   corporate exits), Intent/Verdict types
  broker/          fee schedule (effective-dated), account model (buying power), SimBroker
  ledger/          SQLite store (WAL, one writer via an OS lock), the Decimal ledger with FIFO
                   tax lots, marks, corporate actions applied, tax estimates
  engine/          executor (the only path from an order to a fill), the Desk (US specifics),
                   daily jobs (fees, sweep), engine loops, kill switch, meeting progress,
                   the code-sized shadow book that model sizing is measured against
  health.py        alarms and status exit codes shared by watchdog, CLI and API
  notify.py        rate-limited Discord webhook posts, and the live meeting message
  api.py           read-only JSON API on 127.0.0.1 + the authenticated kill switch
  supervisor.py    restarts `ottr run` (and `ottr chat`) with backoff
  service.py       Windows Task Scheduler registration for the supervisor
  archive.py       verified copies of a book, at the cutover and after
  chat/            `ottr chat`: the Discord slash-command bot; reads the API, writes only the
                   kill switch and the owner's meeting call
  cli.py           init | run | supervise | service | chat | meeting | status | check | resume
                   | data | screen | tax | archive | scorecard
```

One engine process is the only writer. Read-only commands, the API and propose-only
meetings open the database read-only or work on a scratch copy. Under model sizing the
engine also writes the shadow book's own database, `shadow.db`, under the same lock.

### Time and the session

Every task reads an injectable clock, and every rule that depends on the market reads the
NYSE calendar (Alpaca's, stored in the book so a restart or `ottr status` knows the session
without the network). Nights, weekends and holidays are normal states, not alarms: loops
keep fixed cadences, so heartbeats stay meaningful, and branch on the session. Windows
count sessions, not days, and volatility annualizes by sqrt(252).

### Prices and marks

Quotes come from Alpaca's free IEX feed and must pass a sanity check: two-sided, not
crossed, a spread under 1%, fresh, near the last trade, and within 25% of the previous
close. A split explains a bigger gap on its ex-date. An order always needs such a quote.

Fresh means at most 2 minutes old, timed from when the quote last changed on IEX. The cash
ETF is the exception. A T-bill ETF's quote can sit unchanged for 15 minutes and still be
current (SGOV's did on 2026-11-12, and the desk found it usable in only 265 of 390
minutes). So its age runs from the latest fetch that saw it, but only if some other quote
in that same fetch had just changed, which shows the feed is moving.
- **Outages:** an outage leaves the cached quote aging from its last good fetch, and a
  stuck feed or a market-wide halt vouches for nothing, so both still read as stale.
- **Only the cash ETF:** a halted stock's IEX quote also sits unchanged (OMH's did through
  a 10-minute pause on 2026-11-13, then reopened 20% higher), and the free feed can't tell
  a halt from a calm market.
- **Today's quotes only:** before IEX's first quote of the morning, the snapshot still
  carries the last session's quote, which an ex-dividend morning moves by the dividend, so
  only a quote placed the same day is vouched for.

The book is marked by session:
- In session: the live bid, else the newest delayed SIP minute close.
- Closed: the last official close, restated by any corporate action applied since.

Each equity point records which basis it used.

### A council meeting

1. Code builds the packet: the session, each asset's indicators and events (earnings,
   corporate actions), breadth from the sector ETFs, the macro block (VIX, rates, the
   curve, credit spreads), and the book (holdings, caps, the sleeve, blocked BUYs and
   why, recent fills, the last meeting's summary; the formula's target weights only when
   code sizes, so a sizing chair doesn't anchor on them).
2. Claude, GPT and Gemini each return a stance for every asset (BUY / SELL / HOLD,
   conviction 0-1, thesis, key risk) through their lenses: risk and regime, quant and
   technical, cross-asset risk appetite. The answer is one object keyed by ticker, in both
   rounds, and the Claude API enforces its JSON Schema as Claude writes, so a repeated,
   invented or missing ticker can't be expressed; the CLIs get the same shape from the
   prompt. Every answer is still validated in code, and one that fails is asked for once
   more, never guessed at. The chair's trades stay a list checked by code alone: a
   schema-constrained list may end early, and a lost trade would look valid.
3. Round 2, where they split (`council.debate`): for each asset whose stances differ, every
   analyst reads the others' cases (anonymized, as the chair sees them) and gives a final
   stance with a reply to the strongest point against its own. Round 1 stays independent,
   so no view anchors on another and the scorecard grades each model's own call. Round 2
   exists because the chair, settling every split alone, bought what all three backed (24
   of 26 from 2026-10-22 to 11-16) and almost never a lone BUY (2 of 24), whose author never
   defended it. An analyst that fails round 2 keeps its round-1 stance; agreement isn't
   argued again, so a meeting without a split costs nothing extra.
4. Code tallies the final stances and gives the tally to the chair as a fact.
5. The chair returns at most 3 trades: `BUY {asset, conviction, weight_pct}` (no
   `weight_pct` when code sizes) or `SELL {asset, fraction_of_position}`. If the chair fails (its CLI signed out, a
   timeout, JSON it can't repair), the fallback chair (GPT) gets the same prompt, so one
   provider being down doesn't cost the meeting. The record and the Discord post say who
   chaired and why; if both fail, the meeting abstains.
6. Code enforces the rules: no BUY without an analyst's final BUY (a model talked out of
   its BUY in round 2 no longer backs one), no SELL of what isn't held, no BUY of a blocked
   asset (sunset, earnings blackout, corporate action), each dropped with its reason.
7. Each surviving trade becomes an Intent for the executor.

The record keeps round 1 as `analysts` (and the `stances` table) and round 2 as `debate`
(and `debate_stances`), so both can be graded.

Progress is reported through a callback that does no I/O, folded into one
`MeetingProgress` state that `GET /api/council` serves and one Discord message shows,
edited as the meeting moves. A slow reader or a Discord outage can't delay a meeting.

### Grading the calls

The record of every meeting keeps which model, at what effort, wrote each report and
chaired (`models`, and `model`/`effort` on `chair`: the model that answered, which for the
API can be its fallback and for codex is whatever its own config runs). The scorecard
(`council/scorecard.py`, `ottr scorecard`, `GET /api/scorecard`) grades each stance and
kept trade from the meeting day's adjusted close to the close 1 and 5 sessions later,
against SPY, grouped by analyst, model and stance. It grades from the close, not the
stance's raw intraday mid, so a dividend inside the window is never booked as a loss; the
rest of the meeting day goes ungraded. A call not yet due is pending, never zero. Because
each asset is rated twice a session, calls overlap, so every row also counts the
non-overlapping windows its mean rests on and divides its standard error by that count.

Two rows grade the council's process rather than a model: BUYs by how many analysts backed
them in round 1 (do lone ideas pay?), and round 2's final stances by what they did to the
round-1 stance, with the net value of the changes (the asset's excess over SPY, signed by
the direction the stance moved). Round 2 costs a call per analyst when they split; this is
how it shows whether it earns that.

### The watcher, between meetings

The schedule meets twice a day whatever happens. A desk that holds for days to weeks
mostly needs only that, but a break, a gap or a shock in between deserves a look sooner,
and what is worth watching depends on what the desk holds and just decided.
- **Its role:** after every meeting, and every 30 minutes in session, a watcher model
  (Claude) reviews what changed. It returns validated JSON: whether to call a
  meeting now, and up to 8 conditions (a level broken or a percent moved).
- **Code's role:** it checks the conditions every minute and decides whether a call may
  run (in session, away from the close and the schedule, 45 minutes apart, 4 a day, one
  waiting at a time).
- **The owner's call:** the owner can call one from chat too (the button under an /ask
  answer that proposes one, `POST /api/meeting-call`). Code treats it as the watcher's: the
  same limits and the same 4 a day, the same audit entries and Discord posts.
- **The meeting:** a called meeting is an ordinary meeting whose packet starts with why it
  was called and by whom.

The watcher can't trade, size or add a symbol: models judge, code acts. Nor can a called
meeting skip anything: it runs the full council and risk gate, and may do nothing.

**Make-ups** use the same machinery, with code as the caller.
- **When one is held:** a scheduled meeting failed (no prices, an error) or ended without
  a decision (too few analysts, no chair), or the engine was down through it.
- **When it is called:** once live prices answer again (checked every minute; this is
  what failed on 2026-11-06) and `call_blocked` allows it. Models can't be checked without
  a call, so a make-up that fails on them is retried after the gap.
- **When it is dropped:** when it can't run that day (`makeup_expired`), including when
  the next scheduled meeting is less than the gap away. That meeting then stands in for it.

Each try counts toward the daily limit, so an outage can't turn into a stream of
meetings. The held make-up is part of the watcher's persisted state (`WatchState.makeup`),
so it survives an engine restart.

### From Intent to fill

The executor drains one priority queue. Protective exits (stop, de-risk, trim, corporate
exit) run before council orders, and the cash sweep goes last. For each Intent it:

1. claims the idempotency key, so a repeated or retried Intent can never fill twice;
2. has the Desk gather a fresh context (session, sane quote, book, buying power, events);
3. runs the gate, which returns an exact Verdict or a rejection with its reason. A BUY
   short of cash while SGOV is held is funded by selling SGOV first (never less than
   the minimum trade, which the gate would refuse);
4. has the SimBroker fill it as Alpaca would fill a marketable limit order (BUY at the
   ask, SELL at the bid, rounded to the tick against us, fractional to 1e-9 only where
   the asset is fractionable), and commits the fill, its lots, the order status, the
   cooldown and the audit row in **one** SQLite transaction (in dry run it records the
   verdict instead).

A transient rejection (a bad quote, the market closed, a corporate action not yet applied)
is deferred and retried; a dry-run verdict doesn't block real execution later.

## Risk policy

**Sizing (BUYs only).** A BUY's target weight is the chair's `weight_pct` under model
sizing (see [Who sizes](#who-sizes)), else the formula's: `1.5% / annualized vol x
conviction`, with per-class volatility floors, quartered when the regime is CHOPPY or
unknown. Either way it is capped:
- broad ETFs at 20 to 25% (EEM, SLV and PDBC lower);
- single stocks at 8%, and all stocks together at 40% of equity;
- SGOV uncapped (it is cash, outside gross exposure).
With no volatility to judge the risk by, the chair's weight is held to the formula's,
which counts an unknown vol as high.

Code buys only the gap to the target, clamped by `max_trade_usd`, 90% gross exposure and
a 2% cash reserve; anything under $100 is dropped. Single stocks also need their next
earnings report known to be more than 5 sessions away.

### Who sizes

`sizing.sizer` says who sizes the council's BUYs: `"model"` (the chair) or `"code"` (the
formula). The shipped config says `"model"`, as an experiment: the formula kept the desk
mostly in SGOV (about 1.5% risk per position at full conviction), and the owner wanted to
see whether the model sizes better than code, measured rather than assumed.

- **What the chair may do:** give each BUY a `weight_pct` in (0, 100], the % of equity
  the whole position should be after the BUY. Code only tops up to it; to cut a
  position the chair SELLs. It never names dollars or shares.
- **What code still does:** everything else. The gate clamps the weight to the
  per-position caps, gross exposure, the stock sleeve, `max_trade_usd` and the cash on
  hand; every BUY block (earnings, corporate actions, halt, cooldown) applies as before;
  a weight on anything but a council BUY is refused (`bad_weight`). The verdict records
  both the size taken and the formula's target at the same conviction.
- **What the chair sees:** the facts it needs (each asset's volatility and regime, the
  caps, gross exposure, the sleeve), never the formula's targets, so the comparison
  measures its judgment rather than how closely it copied the formula.

**The shadow book.** Just before the first BUY the chair sizes, the engine copies the live
book into `shadow.db` (next to `ottr.db`). From then on the shadow gets every council
trade with the weight taken off, so the formula sizes each BUY from the same conviction,
and everything the desk does on its own: corporate actions, fees, the sweep, deferred
retries, and the risk monitor on its own holdings. It goes through the same gate,
executor and simulated broker at the same moments and quotes, and gets an equity point
whenever the live book does. So the two books differ only in who sized the BUYs. A
holding only the shadow has can't be sold by the council, which never sees the shadow;
once that asset leaves the universe the shadow sells it by itself.

The shadow is quiet: nothing about it reaches Discord or the council. `ottr scorecard`
and `GET /api/sizing` compare the two books (return, max drawdown, daily volatility,
time in cash, council BUYs, and how the chair's sizes ran against the formula's), and
`ottr status` shows one line. It is too early to judge before 20 closes.

A shadow lives only while model sizing does: an engine started with `sizer = "code"`
retires it (renamed, never deleted), and so does one that finds a shadow forked from
another book. The archive copies and retires it with the book.

**The next report.** One reader (`events/view.py`) answers for the gate, the screener
and the council packet. A date on Alpha Vantage's calendar is exact. Most dates are only
listed a few weeks ahead, so a stock that has just reported has none; its last report
then gives a floor. The next report covers the following quarter, which can't end sooner
than 12 weeks after the reported one, and a quarter isn't reported before it ends. The
floor counts only when:
- the last report's date carried a time of day, which Alpha Vantage adds once a date is
  confirmed (a date without one is its estimate, and is listed again a week later when
  it passes with no report);
- the calendar has been fetched since that day, so a postponement would have shown;
- it is still more than 5 sessions away.

Otherwise the date is unknown and the BUY is blocked. The packet words a floor as "at
least N sessions away", never as a date. Measured on the live calendar on 2026-11-11:
right after a report only 174 of 2,974 companies had their next date listed; of dates a
week or more past, 161 of 337 estimates had been listed again against 4 of 1,616 dates
with a time; consecutive period ends were always 91 or 92 days apart, and no report
came sooner than 8 days after its own period end.

**The gate.**
- **Any order:** a council decision older than 15 minutes is dropped. Every order needs
  the regular session and a sane quote.
- **BUYs only:** the drawdown halt, a cooldown, a risk action during the meeting, the last
  10 minutes of the session, a sunset member, an unknown earnings date, a stock whose IEX
  quote was usable too rarely last week (below) or a pending corporate action each block
  a BUY, never a SELL.
- **Small SELLs:** a council SELL under the minimum is refused; a protective one never
  is.

**The monitor (every 60s in session, from 5 minutes after the open).**

- *Trailing stop:* each position gets its distance when it opens: 2x the move its
  volatility implies over 10 sessions, clamped to 3 to 15% (10% when vol is unknown).
  The distance never changes and the high-water mark only rises, so a stop never loosens.
  A gap through the stop overnight sells at the bid and says so. While a holding's IEX
  quote is unusable (a thin book can read 2 to 5% wide while the national quote is a cent
  wide), its last IEX trade from the past 2 minutes stands in: IEX doesn't trade through
  the national best, so the print is where the market is. It can trip the stop, whose
  sale waits for a usable quote and fills at that bid, but never raises the high-water
  mark. Replaying RPRX's 2026-11-13 session, this cut its blind minutes from 65 to 1.
- *Trims:* back to the cap when a weight exceeds it by 5 points, and the stock sleeve
  back to 40% pro rata.
- *Drawdown breaker:* at 15% off peak, block BUYs and sell 25% of each holding. Those
  sales are re-issued under one key until they fill, so a deferred one still happens the
  next session. It resumes under 10% drawdown, or after 72 hours with the peak
  re-baselined, or with `ottr resume`.
- *Corporate exits:* a holding facing an action the book can't model (a stock merger, a
  spin-off) is sold the session before it takes effect.

**Fills and accounting.** Amounts are Decimal: cash in cents, quantities to 1e-9.
- **Lots:** every BUY opens a FIFO tax lot and every SELL records which lots it closed,
  with short or long term.
- **Fees:** no commission. The 2026 regulatory fees (SEC section 31, FINRA TAF, CAT) are
  effective-dated in config, accrued exactly per fill and charged once a day rounded up,
  as Alpaca does.
- **Corporate actions**, booked at the start of their effective date:
  - Dividends: owed from the ex-date (a receivable in equity), paid on the pay date.
  - Splits: adjust each lot and restate the stop; whole-share assets get cash in lieu.
  - Cash mergers: pay out at the deal rate.
- **Checks:** `Ledger.check` rebuilds cash, every lot, position, dividend and fee from the
  event log after every change, and `ottr check` does the same on demand.

**Benchmarks.** Every equity point also records SPY buy-and-hold and 60/40 SPY/IEF
(rebalanced monthly), total return from the same day 0, and the after-tax estimate.

## The universe and the screener

The core ETFs live in `config.toml`; the satellites in the database.
- **Membership states:** active, sunset (demoted while held: SELL or HOLD until flat) and
  removed.
- **The screener**, every Saturday, works in stages:
  1. Alpaca's tradable NYSE and Nasdaq stocks that the SEC lists as companies.
  2. Liquidity floors; the 1,200 most traded go on.
  3. 13+ months of adjusted bars against hard gates.
  4. SEC profiles saying "operating company" for those that passed.
- **The score** ranks percentiles of vol-adjusted 12-1 month momentum, momentum net of
  SPY, path efficiency, nearness to the 52-week high, the size the risk model would
  allow, low correlation with SPY and rising volume.

Hysteresis keeps a stock near the cut line from being bought and sold every week:
- a 14-day tenure;
- kept while in the top 12;
- at most 2 changes a week;
- a 15-point margin for a challenger;
- a 28-day cooldown after a demotion.

A correlation filter (0.75 with any member) keeps the sleeve diversified, and a quote
filter keeps it tradable. The free feed is IEX's own book, so a stock whose IEX quote was
usable less than 75% of the sampled minutes over the last week is skipped, or demoted if
it is a satellite. Members are sampled every minute and the latest screen's top 40 every
15 minutes (the `quote_quality` table, schema v4); a minute with no usable quote for any
symbol is the feed failing and isn't sampled. The week is the last 5 completed sessions,
never today's partial one. A liquidity provider can leave IEX mid-week (RPRX fell from
about 51,000 IEX quote updates a day in October to 4,300 on 2026-11-13), so between
screens the gate reads the same week and refuses to add to a satellite under the line; it
can still be sold, and Saturday's screen decides whether it stays.

## Tax

Tax is an estimate replayed from the lots, never stored in them, so the economic book
stays exact and a corrected rule applies to all history at once.
- **Wash sales:** 30 days either side; the loss moves into the replacement's basis and
  holding period.
- **Terms and collectibles:** short vs long term; GLD and SLV long-term gains are
  collectibles.
- **Netting:** Schedule D netting with the $3,000 deduction and its carryforward.
- **Dividends:** qualified or ordinary by class.
- **Rates:** the owner sets them in `[tax]`.

## Operations

- **Supervisor + Task Scheduler.** The task starts the supervisor at logon and checks it
  every 5 minutes. The supervisor restarts the engine with backoff, as the user, because
  the Codex and Antigravity CLIs are signed in under that profile. Claude goes through the
  Claude API with `CLAUDE_API_KEY` from `ottr/.env`, so no CLI sign-in can lapse under
  it; `council.claude_backend = "cli"` puts it back on `claude -p` and the subscription,
  where its own long-lived token (`CLAUDE_CODE_OAUTH_TOKEN`) keeps a Claude Code sign-out
  from signing the engine out.
- **Events feeds** refresh on their own cadences:
  - FRED: every 12h.
  - Earnings: daily (one Alpha Vantage call).
  - Corporate actions: every 4h, and at once for a new member.
  - SEC lists: weekly.

  A snapshot far smaller than the real thing is refused, so a bad response can't erase
  good data, and data older than its limit reads as unknown.
- **Watchdog alarms:** these fire on:
  - a stale task, judged by its schedule for the council and the screen;
  - a risk monitor blind on a holding for 5 minutes (no usable quote and no recent
    trade; `ottr status` shows it at once);
  - a stale events feed;
  - a corporate action that needs a person;
  - a ledger that doesn't balance;
  - an API that can't bind.

  An alarm needs 5 minutes clear to resolve.
- **Notifications.** Discord webhook posts are queued and rate-limited, with alarms on a
  separate budget. A post Discord can't be reached for waits at the head of the queue and
  is retried with backoff, so an outage delays posts instead of losing them; only a post
  Discord refuses (a deleted webhook) is dropped. Each council meeting gets one live
  message; screens and corporate actions get a digest.
- **Kill switch.** Set with `OTTR_DRY_RUN=1`, in config, or via `POST /api/kill-switch`
  (and `/kill` in chat). It's persisted, and the API can't release a dry run that config
  imposes.
- **Discord chat.** `ottr chat` is a slash-command bot the supervisor runs as a second
  child. /status, /positions, /meeting and /screen are plain code over the API; /ask is a
  model answer with a rolling-hour budget. On the Claude API it starts from a snapshot of
  the desk and can make up to 8 read-only lookups (a tool loop code owns: fixed GETs,
  arguments checked, the last turn with tools off), and it can propose a council meeting,
  which only the owner can call, with a button. Its writes are /kill and /release and that
  meeting call, so no chat command can trade. Alerts stay on the webhook, so they arrive
  when the bot is down.
- **Archive.** `ottr archive` makes a verified copy of any book version (SQLite backup
  API, integrity check, config, logs, a note with the commit), and with `--retire` sets
  the original aside for a new one.

## Lessons carried over

| Problem | Design answer |
|---|---|
| Importing the portfolio module rewrote live state | One writer, enforced by an OS lock; everything else is read-only |
| A corrupt state file was reset to a fresh $10k book | SQLite transactions, no hand-rolled JSON state |
| A failed volatility fetch became 0, which the sizer read as "calm" | Unknown is `None`; unknown vol sizes small |
| Correlation was computed on price levels, or across mismatched days | Correlation of daily log returns, aligned by date |
| A halt blocked the exit of a demoted asset | A SELL needs only a position |
| The drawdown breaker could deadlock in cash | It re-baselines after 72 hours |
| `docker stop` hung; no restart policy; down 3 months unnoticed | Supervisor, Task Scheduler keepalive, heartbeats with alarms |
| A split or a dividend would read as a crash | Adjusted history for signals; corporate actions booked; marks restated |

## Status and roadmap

- **Done:** the crypto desk (council, unattended operation, chat, the live meeting
  view), then its conversion to US markets: Alpaca data and the NYSE calendar, the FIFO
  ledger and fees, the gate and SimBroker, events feeds, the engine switch, the risk
  monitor, corporate actions, the stock screener, tax estimates and the cutover tooling.
  The per-model scorecard grades each analyst's stances and the chair's trades at +1 and
  +5 sessions.
- **Next:**
  - **Measure:** grade the screener's picks against SPY before trusting the score more,
    and let the scorecard accumulate before judging a model change on it.
  - **Phase 2, options:** the model gives direction, horizon and a structure type (long
    call or put, covered call, cash-secured put, verticals). Code picks expiry and strikes
    by DTE and delta rules and sizes by maximum loss, with contract fees, exercise and
    assignment.
  - **Phase 3, live:** an Alpaca broker behind the seam, reconciliation at start-up, and
    broker-side stop orders so stops survive the PC being off.
  - **A dashboard** on the API.
- **Open question:** does the chair size better than the formula? The shadow book
  answers it (see [Who sizes](#who-sizes)); after enough closes, keep the better sizer
  or tune `sizing.target_risk_pct`, the formula's knob.
