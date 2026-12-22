# OTTR: the US-markets paper desk

A paper-trading desk for US markets where three models analyze and code acts. Design and
rationale: [`../docs/DESIGN.md`](../docs/DESIGN.md).

- **Universe:**
  - 16 core ETFs: stocks, bonds and cash, commodities, real estate.
  - Up to 6 single stocks: satellites a weekly code screener picks (40% of equity at most).
  - SGOV holds idle cash.
- **Council:** Claude (Claude API), GPT (Codex CLI) and Gemini (Antigravity CLI) each give a stance per
  asset as validated JSON at 10:15 and 15:15 New York time on trading days. Where they
  split on an asset, each reads the others' cases and gives a final stance (round 2). A
  Claude chair decides on the anonymized reports of both rounds, and GPT stands in if the
  chair fails. The chair never gives dollar amounts or share counts; it sizes each BUY
  as a % of equity (`sizing.sizer = "model"`), which code clamps to every cap.
- **Code:**
  - **Sizing:** enforces the caps on the chair's sizes, and sizes the same decisions by its
    own formula (vol target x conviction x regime) in a shadow book, so the two can be
    compared (see [Who sizes](#who-sizes)). With `sizer = "code"` the formula sizes the
    live book.
  - **Gate:** runs the pre-trade gate (session, quote sanity, caps, sleeve, earnings blackout, corporate actions).
  - **Protective monitor:** volatility-scaled trailing stops set at entry, gap exits, concentration and sleeve trims, the drawdown breaker with persistent de-risking.
  - **Fills:** books simulated fills the way Alpaca would fill a marketable limit order, with the 2026 regulatory fees, in an exact Decimal SQLite ledger with FIFO tax lots.
- **Market data:** Alpaca's free feed (IEX quotes, SIP daily bars), the NYSE calendar,
  FRED macro series, Alpha Vantage earnings dates, the SEC's company lists and Alpaca's
  corporate actions (dividends, splits and cash mergers are booked; anything else is
  exited the session before it takes effect).
- **Operations:**
  - A supervisor restarts the engine.
  - A watchdog raises alarms.
  - Discord gets rate-limited notifications and a live view of each meeting.
  - A loopback-only JSON API serves the book and holds the kill switch.
- **Chat:** an optional Discord bot answers slash commands. It reads through the API and
  can't place a trade.

## Setup (Windows host, where the model CLIs are signed in)

```bash
cd ottr
python -m venv .venv          # Python 3.11+
.venv/Scripts/pip install -e ".[dev]"
.venv/Scripts/ottr data --check   # every feed answers with your keys
.venv/Scripts/ottr init           # opens the $10,000 book, loads the market data, runs the first screen
```

Secrets go in `ottr/.env` (gitignored; copy `.env.example`). The CLI reads it at start-up,
and real environment variables take precedence:

| Variable | What it does |
|---|---|
| `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` | Alpaca market data (a free paper account; OTTR never sends Alpaca an order) |
| `ALPHAVANTAGE_API_KEY` | earnings dates (one call a day); without it no single stock can be bought |
| `SEC_USER_AGENT` | your name and email for the SEC (the screener's company lists and profiles) |
| `CLAUDE_API_KEY` | Claude for the council, the watcher and `/ask`, through the Claude API (billed per token; see [Model sign-in](#model-sign-in)) |
| `CLAUDE_CODE_OAUTH_TOKEN` | only with `claude_backend = "cli"`: Claude's own long-lived CLI sign-in for the engine |
| `DISCORD_WEBHOOK_URL` | where meetings, fills, risk events, screens and alarms are posted (optional) |
| `OTTR_API_KEY` | 16+ chars; enables `POST /api/kill-switch` and `POST /api/meeting-call` (the GETs need no key) |
| `OTTR_DRY_RUN=1` | kill switch from config: record "would fill" verdicts, never fill |
| `DISCORD_BOT_TOKEN`, `CEO_DISCORD_ID` | the chat bot (see [Discord chat](#discord-chat)) |
| `OTTR_CHAT_ALLOWED_IDS`, `DISCORD_GUILD_ID` | optional chat allow-list and server |

Set your tax rates in `config.toml` under `[tax]` (federal and state) for the after-tax
estimates.

### Model sign-in

Claude (an analyst, the chair, the desk watcher and `/ask`) runs through the Claude API
with `CLAUDE_API_KEY`, on the model `council.claude_model` names (`claude-opus-5-6`).
There's no CLI to sign in or out, and every call logs its token counts in `engine.log`.
GPT and Gemini run through their CLIs, `codex` and `agy`, signed in under your Windows
profile. GPT runs whatever model `~/.codex/config.toml` names; Gemini runs
`council.gemini_model`, which must be one `agy models` lists. Google retires names, so
`ottr data --check` checks that it still is.

Claude's effort is set per job, because each level costs time and tokens:
- **The council** (analyst and chair) runs at `council.claude_effort` (`xhigh`). It is
  Claude's own setting: `council.reasoning_effort` is GPT's, so raising one doesn't slow
  the other. Measured on 2026-12-21 with Opus 5.6: the analyst took 31s and the chair 13s,
  against the 300s `council.timeout_sec`. If the log shows the chair timing out and GPT
  standing in, lower `claude_effort` to `high` or raise the timeout.
- **The watcher** runs at `watch.effort` (`high`): a review every 30 minutes is a triage
  call.
- **`/ask`** runs at `chat.effort` (`low`), so replies stay quick.

It bills per token to the key's Console account. On Opus 5.6 ($4 in, $20 out per million
tokens) a meeting costs about 25 cents and a watcher review about 5, so at two meetings and
about 15 reviews a trading day, expect roughly $25 to $35 a month.

Set up the key:
1. In the [Claude Console](https://console.anthropic.com), add credits under Billing, then
   create a key under API keys.
2. Put it in `ottr/.env` as `CLAUDE_API_KEY=...`.
3. Check it: `ottr data --check` has a Claude API line (a model lookup, no tokens).
4. Restart the engine: `ottr service stop`, then `ottr service start`.

If the model declines a request on policy grounds, the API answers it with a fallback model
in the same call; the log names the model that answered.

To go back to the `claude` CLI and your subscription, set `claude_backend = "cli"` under
`[council]` in config.toml. Then give the engine its own CLI sign-in, so signing out of
Claude Code on this PC doesn't sign the engine out (that happened on 2026-10-23: the chair
failed and a meeting abstained):
1. In a terminal, run `claude setup-token`. It opens a browser sign-in and prints a token
   that lasts about a year.
2. Put it in `ottr/.env` as `CLAUDE_CODE_OAUTH_TOKEN=...`.
3. Restart the engine.

When a model can't sign in, the watch alarm on Discord says how to fix it:
- A rejected or missing API key, or no credit left: make a new key (or add credit) and restart.
- A signed-out CLI: sign it back in from a terminal on this PC.
- A rejected CLI token (expired or revoked): make a new one and replace it.

A meeting survives one provider being down:
- An analyst that fails drops out. Two of the three are enough.
- If the chair fails, the fallback chair (`council.chair_fallback`, GPT) decides on the
  same anonymized reports. The meeting's Discord post says who chaired and why.
- The watcher has no stand-in: it alarms until its model works again.

## Commands

| Command | Writes? | What it does |
|---|---|---|
| `ottr run` | yes (holds the lock) | the engine (see [The trading day](#the-trading-day)) |
| `ottr supervise` | no (its child does) | runs `ottr run` (and `ottr chat` when it's set up), restarts each with backoff |
| `ottr init [--no-seed]` | yes | opens the book once, then loads the calendar, bars, events feeds and the first screen |
| `ottr data --check [--symbols A,B]` | no | checks Alpaca, FRED, Alpha Vantage, the SEC, corporate actions and the Claude API with your keys |
| `ottr screen [--top N]` | no | runs the stock screener now and shows what it would change (a few minutes) |
| `ottr tax [--year Y] [--detail]` | no | tax ESTIMATES: gains by term, wash sales, dividends, estimated tax, after tax |
| `ottr scorecard [--json]` | no | grades each analyst's stances (by model) and the chair's trades at +1 and +5 sessions, and compares the chair's sizing with the formula's (see [Scorecard](#scorecard)) |
| `ottr watch` | no | asks the desk watcher now what it would watch for and whether it would call a meeting (a scratch copy) |
| `ottr status [--json]` | no | health, the book (with after-tax equity), risk state, benchmarks, schedule |
| `ottr check` | no | replays the ledger; exits 2 if the books don't balance |
| `ottr meeting [--execute]` | no (yes with `--execute`) | one council meeting now; without `--execute` on a scratch copy |
| `ottr resume` | yes | clears a drawdown halt and re-baselines the peak (the shadow book's too) |
| `ottr archive DEST [--retire]` | renames with `--retire` | a verified copy of the book (any version, with its shadow book) with config, logs and a note; `--retire` then sets the original aside |
| `ottr chat [--check] [--standby]` | no (its own `chat.db`) | the Discord slash-command bot |
| `ottr service install\|status\|start\|stop\|restart\|uninstall` | Task Scheduler | the supervisor as a logon task; `stop` lets queued orders finish |

`ottr status` exit codes, for scripts: **0** healthy, **1** degraded (an alarm is active),
**2** ledger problem (same as `ottr check`), **3** engine not running.

## The trading day

Times are New York time; the engine follows Alpaca's NYSE calendar (holidays, early
closes, DST).

- **Overnight, from midnight:** corporate actions that take effect today are booked:
  - a dividend's receivable on its ex-date;
  - a split's new shares, with the stop restated;
  - a cash merger's payout.

  With the market shut the book is marked at the last official close, restated by what
  was applied since, so equity doesn't jump.
- **09:30 open:** quotes arrive; stops wait until 09:35, because the opening prints are
  noise. A holding that gapped through its stop overnight is sold at the bid.
- **10:15 and 15:15 meetings:** on an early close the later one moves to 45 minutes
  before the close. BUYs stop 10 minutes before the close. A meeting that fails, or that
  the engine was down through, is made up the same day (see
  [Make-up meetings](#make-up-meetings)).
- **In between, the watcher:** after every meeting and every 30 minutes, Claude reviews
  what changed and may call a meeting (see [The desk watcher](#the-desk-watcher)).
- **15:45 sweep:** cash above 5% of equity buys SGOV; a BUY short of cash sells SGOV first
  (at least the $100 minimum trade, however small the shortfall).
- **The close:** the day's regulatory fees are charged (rounded up, as Alpaca does). Once
  the official close is final (16 minutes later on the free plan), an equity point is
  recorded with the SPY and 60/40 benchmarks and the after-tax estimate.
- **Saturday 08:00:** the stock screener promotes and demotes satellites.

Engine tasks: market 60s, jobs 60s (fees, sweep, events feeds, deferred retries), risk 60s
in session, equity 15 min in session and once per close, council by the schedule (and
when the watcher or a make-up calls one), watch 60s in session, the screen weekly,
watchdog 60s.

## Running unattended

```bash
.venv/Scripts/ottr service install --dry-run   # review the task first
.venv/Scripts/ottr service install             # registers "OTTR Engine" for the current user
.venv/Scripts/ottr service start               # or just sign out and back in
.venv/Scripts/ottr status                      # healthy within about a minute
```

Install from the checkout you'll keep (the main one, not a temporary worktree): the task
points at this checkout's `.venv\Scripts\pythonw.exe`. Re-run `service install` after
moving the checkout or recreating the venv.

At your logon, and every 5 minutes after (a keepalive that does nothing while it's
already running), the task starts `pythonw -m ottr.cli supervise` as you, with no console
window:
- It runs as you because the codex and agy CLIs are signed in under your profile (Claude
  uses the API key: see [Model sign-in](#model-sign-in)).
- It starts at **logon, not boot**: turn on Windows automatic sign-in if the PC has to
  recover from a reboot on its own.
- Keep the PC awake from 9:00 to 16:30 on trading days.

Logs, all in `data/logs/` and rotated at 5 MB: `engine.log`, `supervisor.log`,
`engine.out.log` (anything printed before logging started, such as a crash traceback),
and for the chat bot `chat.log` and `chat.out.log`.

To update the code: `ottr service stop`, `git pull`, `pip install -e ".[dev]"`,
`ottr service start`.

## Alarms

The watchdog checks every minute. An alarm is raised when:

- **A task is stale:** its last *success* is older than 3x its interval. The council is
  judged by its schedule (a missed meeting) and the screen by its weekly slot.
- **The risk monitor is blind:** a held asset has had no usable live quote and no IEX
  trade in the last 2 minutes for `engine.blind_alarm_after_sec` (5 minutes), so its
  stop isn't enforced. `ottr status` shows a blind holding at once; the alarm waits,
  because a thin IEX book loses its quote for a minute or two many times a day while the
  stock keeps trading. Until the quote is usable again the monitor judges the stop on
  the last IEX trade.
- **An events feed is too old:** corporate actions or earnings dates count as unknown,
  which blocks the BUYs they guard.
- **A corporate action needs a person:**
  - it is in effect but not applied (and why);
  - a holding faces one the book can't model;
  - a holding was carried through one;
  - one was applied and then withdrawn by the source.
- **The books don't balance:** `ottr check` would fail.
- **The API couldn't bind its port.**

An alarm resolves after it has been clear for 5 minutes. Discord gets one post per raise
and resolve, a reminder every 6h while an alarm stays active, and at most one post per
alarm per 30 min while it flaps. Events and alarms have separate budgets, so a burst of
fills can't crowd out an alarm. Every raise and clear is also in the audit log.

When Discord can't be reached (this PC's network is down, or Discord is), posts wait in
order and go out once it answers. After an outage of more than 2 minutes, a post first
says how long Discord was unreachable, and each held post says when it happened. Posts
still waiting are lost on a restart; the engine re-raises the alarms that persist.

The engine can't report its own death. Restarts are covered by the supervisor, and by
the next start (it posts that the previous run didn't shut down cleanly). A machine that
is simply off shows up as exit code 3 from `ottr status`.

## The desk watcher

Between the scheduled meetings, Claude (the council's `claude_model`) watches the desk.
After every meeting, and every 30 minutes in session, it reads what changed since the last
meeting and answers two questions:
- **Call a meeting now?** It answers yes only when something material changed that the last
  meeting didn't weigh: a holding breaking down, a level that mattered breaking, or a shock
  across assets.
- **What to watch until the next meeting?** Up to 8 conditions: an asset below or above a
  level, or moving more than some percent either way. Code checks them every minute on
  live quotes; one that is met calls a meeting and is used up.

**The limits are code:**
- in session only, and none in the last 45 minutes;
- at least 45 minutes after the last meeting and before the next scheduled one;
- at most 4 called meetings a day;
- never while a meeting runs, and one call waiting at a time.

The owner can call a meeting too, with the button under an `/ask` answer that proposes one
([Discord chat](#discord-chat)). The same limits apply, and the owner's calls, the
watcher's and [make-ups](#make-up-meetings) share the 4 a day.

A condition that is unpriced, more than 25% from the price, or already met is dropped and
said so.

The watcher can't trade. A called meeting runs the full council and the same risk gate;
its packet opens with why it was called and by whom, and the chair may well decide nothing.
Discord gets a post when the watched conditions change, when a meeting is called (by whom
and why), and when a call is refused (and why). `/status`, `ottr status` and `GET /api/council` show
what it is watching. `ottr watch` asks it what it would do right now, changing nothing.
`[watch]` in config.toml holds every limit, the model and how often it reviews
(`enabled = false` turns it off).

### Make-up meetings

A scheduled meeting can fail: with no live prices (on 2026-11-06 the router's DNS was
down from 08:42 to 13:54 ET, so the 10:15 meeting failed on "no price for any asset"), or
with too few models answering (the meeting abstains). The engine can also be down through
one. Either way code holds a make-up and calls it the same day:
- **when live prices answer again**, checked every minute;
- **within the called-meeting limits above:** 45 minutes from any meeting, none in the last
  45 minutes, and it counts toward the 4 a day. A make-up that fails again (the models
  still down) is retried 45 minutes later.

A make-up's packet says which meeting it stands in for. It is dropped when the session
ends, the close is too near, today's calls are used up, or the next scheduled meeting is
less than 45 minutes away (that meeting then stands in for it). So in practice only the
10:15 meeting can be made up: 15:15 is already 45 minutes before the close. Any meeting
that decides settles a held make-up.

Discord posts **Meeting missed** when one is held, **Make-up meeting called** when it
runs, and **No make-up meeting** (and why) when it is dropped. `ottr status`, `/status` and
`GET /api/council` show a pending one and what it is waiting for.
`make_up_missed = false` under `[schedule]` turns make-ups off.

## Watching a council meeting

A meeting takes a few minutes (the analysts in parallel, round 2 if they split, then the
chair). When it starts, the webhook posts one message and edits it as the meeting moves:
each analyst's view and calls as they finish, round 2 (the assets argued, and who changed
which stance or held), the chair's decision, the trades code dropped (a BUY in an earnings
blackout, a sunset satellite, an unmodeled corporate action) and, once recorded, the risk
gate's answer per trade (filled, dry run, deferred or rejected, and why). The usual
summary post follows, and so do fill posts. `/status` in the chat bot reads the same
progress from `GET /api/council`.

`[alerts]` in config.toml: `live_meeting = false` turns the live message off, and
`live_edit_sec` (1 to 60) sets the spacing between edits.

## HTTP API (for the dashboard)

Read-only JSON on `http://127.0.0.1:8765/api` (loopback only, enforced), through its own
`mode=ro` SQLite connection, so it can't write to the ledger. Its two writes, the kill
switch and a meeting call, go to the engine, which records them.

| Endpoint | Returns |
|---|---|
| `GET /api/health` | alarms, task heartbeats, ledger check, kill switch |
| `GET /api/heartbeats` | per-task heartbeat age vs its stale limit |
| `GET /api/book` | equity, after-tax estimate, cash, dividends owed, P&L, risk state, the session, SPY and 60/40 benchmarks |
| `GET /api/positions` | holdings marked (live, delayed or at the close), with stop levels |
| `GET /api/equity?since=&until=&max_points=` | the equity curve with the benchmarks and after-tax equity |
| `GET /api/fills?limit=&before=` | fills, newest first |
| `GET /api/meetings?limit=&before=` | meetings with every analyst's stance and the gate's verdicts |
| `GET /api/meetings/{id}` | one meeting in full, including the packet the models saw |
| `GET /api/audit?kind=&since=&limit=` | the audit log |
| `GET /api/council` | a running meeting's progress, the next and the last meeting |
| `GET /api/universe` | the members (class, cap, buyable, fractional) and the satellites |
| `GET /api/screen` | the latest stock screen, the satellites and recent membership changes |
| `GET /api/scorecard` | the scorecard as JSON, the numbers `ottr scorecard` prints |
| `GET /api/sizing` | the chair's sizing vs the formula's: the live book vs its code-sized shadow (see [Who sizes](#who-sizes)) |
| `GET/POST /api/kill-switch` | read, or engage/release the runtime dry run |
| `GET/POST /api/meeting-call` | whether a meeting may be called now (and why not), or call one |

Both POSTs need `Authorization: Bearer $OTTR_API_KEY`. An empty POST to the kill switch
engages it:

```bash
curl -X POST -H "Authorization: Bearer $OTTR_API_KEY" http://127.0.0.1:8765/api/kill-switch
curl -X POST -H "Authorization: Bearer $OTTR_API_KEY" -d '{"engaged": false}' http://127.0.0.1:8765/api/kill-switch
```

A meeting call needs `why` (what the council should weigh, at most 400 characters). It is
held to [the watcher's limits](#the-desk-watcher): 200 when it is queued, 409 with code's
reason when it is refused:

```bash
curl -X POST -H "Authorization: Bearer $OTTR_API_KEY" -d '{"why": "TLT broke its 50-day EMA"}' http://127.0.0.1:8765/api/meeting-call
```

An optional `"by"` labels who asked in the audit log. The state is stored in the ledger,
so it survives a restart, and it can't release a dry run that config or `OTTR_DRY_RUN`
imposes. Money fields from the ledger are exact decimal strings.

## Stock screener

Every Saturday at 08:00 the engine screens NYSE and Nasdaq stocks for the satellite
sleeve (`ottr init` runs the first screen; `ottr screen` shows one without changing
anything). It is deterministic code; no model can add a symbol.

- **Stages:**
  1. Alpaca's tradable stocks that the SEC lists as companies. Funds, ETFs, ETNs and
     leveraged or inverse names are excluded.
  2. Price of at least $10 and a 20-session median dollar volume of at least $50M; the
     1,200 most traded are kept.
  3. 13+ months of adjusted bars against the hard gates: history, no missing sessions,
     60-session vol of 8 to 70%, above the 200-session average.
  4. An SEC profile saying "operating company", checked only for stocks that passed. This
     is the slow step; profiles are cached 90 days.
- **Score:** percentile ranks of:
  - vol-adjusted 12-1 month momentum 30%
  - momentum net of SPY's 20%
  - efficiency ratio 15%
  - nearness to the 52-week high 10%
  - the size the risk model would allow 10%
  - low correlation with SPY 10%
  - rising volume 5%

  Overextended or pulling back halves it.
- **Membership:**
  - A hard-gate failure demotes at once.
  - A new satellite is kept for 14 days, then while it ranks in the top 12.
  - At most 2 rank-outs or swaps a week; a challenger must beat the weakest satellite by 15 points.
  - Candidates are passed over for:
    - correlation over 0.75 with a member
    - 28 days after a demotion
    - no positive momentum
    - a warning flag
    - a report within 5 sessions, or a next report the desk can't place (see below)
  - A demoted stock that is held stays a member in "sunset" (SELL or HOLD only) until it is sold.
- **Tradable on the free feed:** the desk sees only IEX's own book, where a thinly quoted
  stock can show a spread of several percent for hours. Every member's quote is sampled
  each minute in session and the latest screen's top 40 every 15 minutes.
  - A candidate needs a usable quote (inside `data.max_spread_pct`) at least 75% of the
    time over the last 5 sessions.
  - A satellite below that is demoted, since the desk could neither trade it nor enforce
    its stop.
  - Between screens, a satellite whose last 5 completed sessions fall below that can't be
    bought (the council sees it under BUYS BLOCKED); it can still be sold, and BUYs return
    when its week recovers. The screen then decides whether it stays.
  - A candidate not measured yet waits a week, so a brand-new book's first screen adds
    no stocks until the next Saturday.
  - A minute when no symbol has a usable quote is the feed failing, not each stock's
    book, so it isn't sampled.

- **Earnings:** a stock is promoted, and bought, only when its next report is known to
  be more than 5 sessions away. The screener, the gate and the council packet all read
  that from one place (`events/view.py`).
  - A date on Alpha Vantage's calendar is used as it is.
  - Alpha Vantage lists most dates only a few weeks ahead, so a stock that has just
    reported has none. Its last report then gives a floor: the next one covers the
    following quarter, which ends at least 12 weeks after the reported one, and no
    company reports a quarter before it ends. The ranking shows a floor as `21+` and the
    council packet as "earnings not listed yet, at least 21 sessions away".
  - The floor only counts when the last report's date carried a time of day (Alpha
    Vantage's mark of a confirmed date; without one it is an estimate that may just
    have slipped a week) and the calendar has been fetched since that day.
  - Anything else is unknown and blocks the BUY: no report on record, an estimate, a
    floor within 5 sessions, or a calendar older than `events.max_age_hours`. So a stock
    is open from the day after it reports until about a week before its next quarter
    can end, and again once the next date is listed.

Each run goes to Discord as a digest, to `/screen`, `GET /api/screen` and `/ask`, and is
kept in the ledger. `[screen]` in config.toml holds every threshold.

## Scorecard

`ottr scorecard` (and `GET /api/scorecard`) answers whether the council's calls have any
edge, and whether a model change helped. Every analyst stance and every trade the chair
kept is graded by the asset's total return from the meeting day's adjusted close to the
close 1 and 5 sessions later, and by that return minus SPY's. Rows are split by analyst,
model and effort (`claude-opus-5-6/xhigh`), and stance: a model change shows as a new row
beside the old one. Meetings recorded before the record kept the model show as
`not recorded`.

Two more views grade the council rather than one model:
- **BUYs by backing:** each asset a meeting rated BUY in round 1, by how many analysts did
  (`1 of 3` is a lone idea). It shows whether the ideas the chair passes over would have paid.
- **Round 2:** each final stance where the analysts split, by what it did to the round-1
  stance (`HOLD to BUY`, `held BUY`), and the net value of the changes: the asset's return
  over SPY, counted + when the stance moved toward BUY and - when it moved away. Positive
  means round 2 helped. `council.debate = false` turns round 2 off.
- **Sizing:** under model sizing, the live book (the chair's sizes) against its shadow (the
  formula's); see [Who sizes](#who-sizes).

Read it with its evidence columns. The same asset is rated twice a session, so calls
overlap: `n` counts graded calls, `indep` the calls on one asset whose windows don't
overlap (the real evidence), `days` the distinct meeting days, and `+/-` a rough standard
error of the excess over SPY. A mean inside its `+/-` is noise. A call whose target close
isn't in yet is pending and counts nowhere, never as zero; one on a stock the desk stopped
following has no price. Hit rate: a BUY rose, a SELL fell; HOLD has none.

## Who sizes

`[sizing] sizer` in `config.toml` says who sizes the council's BUYs:
- `"model"` (shipped): the chair gives each BUY a `weight_pct`, the % of equity the whole
  position should be after it. The gate clamps it to the per-position caps, gross
  exposure, the stock sleeve, `max_trade_usd` and the cash on hand, and holds an asset
  with unknown volatility to the formula's size. Every other BUY block applies as before.
  The order's verdict says what the chair asked for, what it got, and the formula's target
  (`the chair asked 20.00%, the formula 2.05%`); Discord's order line shows the size and
  the formula's (`20.0% of equity (the formula: 2.0%)`).
- `"code"`: the formula sizes from the chair's conviction, as before.

**The shadow book.** Under model sizing the engine keeps a second, quiet paper book,
`data/shadow.db`. It is copied from the live book just before the first BUY the chair
sizes (Discord says "Model sizing starts"), then takes every council decision sized by the
formula, plus fees, the sweep, corporate actions and its own stops and trims, with the same
quotes at the same moments. Nothing about it reaches Discord or the council. Compare the
two with `ottr scorecard` (return, max drawdown, daily volatility, time in cash, council
BUYs, and how the chair's sizes ran against the formula's), `GET /api/sizing`, or the
`sizing:` line of `ottr status`. Give it 20 closes before reading much into it.

Switching to `sizer = "code"` and restarting retires the shadow (renamed to
`shadow.db.retired-<time>`, never deleted); switching back later starts a new one. Never
touch `shadow.db` by hand while the engine runs.

## Tax estimates

`ottr tax`, the after-tax line in `ottr status`, and `after_tax` on every equity point
are ESTIMATES, not tax advice. They replay the ledger's FIFO lots:
- **Wash sales:** a loss is replaced by a purchase within 30 days either side; the loss
  moves into the new shares' basis with their holding period.
- **Terms:** short vs long term; GLD and SLV long-term gains are collectibles (at up to 28%).
- **Netting:** Schedule D netting, a $3,000 net-loss deduction and its carryforward.
- **Dividends:** qualified or ordinary by asset class.
- **Rates:** the ones in `[tax]`.

## Discord chat

`ottr chat` is a separate process that talks to you through slash commands. It connects
outbound to Discord (no public URL or open port), reads everything through the API above,
and keeps its own record in `data/chat.db`. It never opens the ledger, and the API has no
trade endpoint. Its only writes are the kill switch and the owner's meeting call, and a
called meeting runs the full council and risk gate, so **no chat command can trade**.

| Command | Who | What it does |
|---|---|---|
| `/status` | owner, allow-list | health, alarms, kill switch, equity and P&L, benchmarks, risk, the session and council schedule |
| `/positions` | owner, allow-list | holdings with their marks, weights, unrealized P&L and distance to the stop |
| `/meeting` | owner, allow-list | the latest council meeting: the chair's decision, each order's result, every analyst's stances |
| `/screen` | owner, allow-list | the satellites, the latest screen's changes and the top of its ranking |
| `/ask <question>` | owner, allow-list | answers from the book, positions, the last meeting, fills, the satellites and health, looking up more as needed; may propose a council meeting |
| `/kill [reason]` | owner, allow-list | engages the kill switch at once (the safe direction) |
| `/release` | owner only | releases it, after a button confirmation |

Everyone else gets a private "only takes commands from its owner" reply, and the attempt is
recorded. `/status`, `/positions`, `/meeting` and `/screen` are plain code, so they work
when the models don't. `/ask` answers one question at a time, at most `per_hour` in any
rolling hour, and stays quiet while a council meeting runs.

### What /ask can look up, and the meeting button

With Claude on the API (`[council] claude_backend = "api"`, the default), `/ask` starts
from the same snapshot and can look up more: any meeting in full (and the packet the
council saw), earlier meetings, more fills, the audit log, the equity curve, the screen,
the universe, the watcher's conditions, full health, and whether a meeting may be called
now, and how the chair's sizing compares with the formula's. Each lookup is a fixed GET on
the API, sent without the key, with its arguments
checked by code: up to 8 per question. The footer says how many it made, and `data/chat.db`
records each one.

When the answer proposes a council meeting, it says why, and the owner gets a **Call a
meeting** button (and **Not now**) under it for 10 minutes. Only the owner can press it,
even under an allow-listed user's answer. The press calls `POST /api/meeting-call`, so the
watcher's limits decide, and a refusal says which one. No button is shown when those
limits already rule a call out. `[chat] lookups = false`, or Claude on the CLI backend,
turns this off: `/ask` is then one model call over the snapshot, with no lookups and no
button.

### Setting it up

1. **Bot application.** In the [Discord Developer Portal](https://discord.com/developers/applications),
   create an application (or reuse the existing OTTR bot). Under **Bot**, use **Reset
   Token** to copy a token. Leave every **Privileged Gateway Intent** off.
2. **Invite it.** Under **OAuth2 > URL Generator** tick the scopes `bot` and
   `applications.commands`, and the bot permissions **View Channels** and **Send Messages**.
3. **Your IDs.** In Discord, **User Settings > Advanced > Developer Mode**, then right-click
   your name > **Copy User ID** (and optionally the server > **Copy Server ID**).
4. **ottr/.env:** `DISCORD_BOT_TOKEN`, `CEO_DISCORD_ID`, optionally `DISCORD_GUILD_ID` and
   `OTTR_CHAT_ALLOWED_IDS`. `OTTR_API_KEY` must be set too, or `/kill`, `/release` and the
   meeting button are refused.
5. **Check, then run.** `ottr chat --check` validates all of this without connecting;
   `ottr service restart` starts the bot next to the engine when `[chat] enabled = true`.

The bot is a second child of `ottr supervise` with its own restart loop: a chat crash
restarts only the chat bot. A problem a restart can't fix (a rejected token, a missing
scope) exits with code 78; the supervisor then stops restarting the bot, posts one alert
and keeps the engine running. Only one bot runs at a time; a supervised bot waits for a
hand-started one to exit and then takes over.

## Tests

```bash
.venv/Scripts/python -m pytest -q -m "not live"   # the suite, offline
.venv/Scripts/python -m pyflakes src tests
.venv/Scripts/python -m pytest -q -m live         # smoke tests against the real feeds (needs the keys)
```
