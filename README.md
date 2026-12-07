# TOFC Internals (v1)

Daily market-internals page for The Orderflow Club student dashboard:

- **Breadth heat calendar**: share of each sector (and the Nasdaq-100) trading above its 20- or 50-day SMA, one square per NYSE session, grouped by month, with QQQ rebased to 100 on top.
- **Rotation map**: the 11 Select Sector SPDR ETFs against SPY (or QQQ). It plots strength and momentum with a 10-session trail and lets you play back sessions. This is an open relative-strength approximation, not an official Relative Rotation Graph.

It has two parts:

1. **A Python job** (`src/tofc_internals`) that runs on Railway after the US cash close. It writes `internals_latest.json` and publishes it to Supabase Storage.
2. **A vanilla JS module** (`web/`) that drops into the existing SPA dashboard as a new view. It uses no framework and no chart library.

Internals describe the market; they are not trade calls.

---

## Free setup (recommended while only you use it): GitHub Actions + Massive free + Supabase free

This setup costs nothing. It uses three free services:
- **GitHub Actions** runs the job. It's free in a **public** repository, where scheduled jobs run reliably.
- **Massive's free plan** supplies the prices: one "grouped daily" request per session, at most 5 per minute, with the previous day's data out after midnight New York time.
- **Supabase Storage's free plan** stores the daily file.

TOFC Internals stays hidden for members (`enabled: false` in the dashboard). You view it yourself by adding `?internals_dev=1` to the dashboard address.

1. **Supabase:** go to Storage, choose **New bucket**, name it `internals` and switch on **Public bucket**.
2. **Massive:** sign up for the free plan at massive.com and copy your API key from the dashboard.
3. **GitHub:** create a **public** repository in the Theorderflowclub organisation, for example `tofc-internals`, and upload the contents of this folder. The code holds no keys.
4. **Repository settings → Secrets and variables → Actions:**
   - Under Secrets, add `MASSIVE_API_KEY` (your Massive key) and `SUPABASE_SERVICE_ROLE_KEY` (Supabase → Project Settings → API → service_role). Paste both yourself; never share them in chat.
   - Under Variables, add `SUPABASE_URL` = `https://yxdridiekjhvaggymjki.supabase.co`.
5. **Actions tab:** open **TOFC Internals daily**, then **Run workflow**. The first run downloads about 16 months of sessions at 5 requests per minute, so it takes about 70 minutes. After that, each weekday run takes a minute or two.
6. **Check it:** open the dashboard with `?internals_dev=1`, go to Market → TOFC Internals and look at "As of".

**How it runs:**
- `.github/workflows/internals.yml` runs Tuesday to Saturday at 05:40, 07:40 and 11:50 UTC, which is after midnight up to about 07:00 in New York.
- `--slot catchup` only does work when the published file is behind the latest closed session, so the extra runs take seconds.
- If the session isn't out yet, a run stays quiet. The last run of the morning fails instead, and GitHub emails you.
- The price cache is kept between runs with GitHub's cache. The monthly keep-alive commit stops GitHub from pausing the schedule after 60 quiet days.

**Good to know:**
- The published file is public: anyone with its exact link can download it, but members can't see Internals in the dashboard.
- The free Massive plan and Supabase's free limits are fine for one viewer. Before showing Internals to members, you need a display/redistribution licence; see Licence tiers below.
- When you outgrow the free setup, Railway is the paid option described below.

## Quick start (no keys, no network)

```bash
pip install -e ".[dev]"
python -m tofc_internals.job --fixtures --dry-run --as-of 2026-12-02
python -m pytest -q
python -m http.server 8790        # then open http://127.0.0.1:8790/web/index.html?internals_dev=1
```

`--fixtures` uses deterministic synthetic prices, so this works in CI and for UI work while the first live backfill runs. The sample in `web/sample/internals_latest.json` is fixture data. It deliberately includes an October divergence, where QQQ rises while breadth is red. It is not market data.

## Running for real

### Backfill (first run)

The first run backfills automatically: one calendar year of visible sessions plus about 130 calendar days of warmup for the 50-day SMA and the rotation z-scores. Bars are cached in `data/cache/bars.sqlite`, keyed by vendor, ticker and date, so later runs only fetch the last couple of sessions.

```bash
export PRICE_PROVIDER=tiingo TIINGO_API_KEY=...       # or massive / yfinance
python -m tofc_internals.job --dry-run                 # computes the latest closed NYSE session
python -m tofc_internals.job --dry-run --as-of 2026-12-02
```

Rate limits are respected:

- **Massive free tier:** at most 5 requests per minute, with one grouped-daily request per session. A full backfill takes about 75 minutes.
- **Tiingo:** about 50 requests per minute, with one request per ticker.
- **yfinance:** chunked, throttled and retried.

### Daily job

```bash
python -m tofc_internals.job --slot auto
```

`--slot auto` reads the New York clock and decides what to do:

| Slot | ET window | Behaviour |
|---|---|---|
| attempt | 18:00–18:29 | Tries the session. If the vendor has no complete session yet, it exits 0 quietly. |
| guaranteed | 00:30–00:59 | Must succeed. If it can't, it exits non-zero and keeps the last good file. |
| retry | 07:00–07:29 | Runs only if the latest file is missing or behind. If it fails, it exits non-zero. |
| anything else | – | Exits 0 and does nothing. |

The job fails closed. An incomplete vendor session (fewer than 90% of names printed, or a missing ETF or benchmark), a schema error, or a coverage collapse on the latest session all exit non-zero, so Railway alerts. In those cases nothing is overwritten. An older run never replaces a newer `internals_latest.json`. Every good run also writes a dated `internals_YYYY-MM-DD.json`.

Log line example (no secrets): `session=2026-12-02 provider=tiingo sp500=503 ndx=101 tape=0.996 coverage_min20=0.973 coverage_min50=0.970 null_cells=2 out=output/internals_latest.json elapsed=41.2s`

Exit codes: `0` ok/skipped, `2` incomplete session, `3` invalid JSON, `4` publish failed, `5` config error.

### Railway (paid alternative)

- **Service:** this repo, Python. `railway.json` sets the start command and the cron.
- **Cron schedule (UTC):** `0,30 4,5,11,12,22,23 * * *`. Railway cron runs in UTC, and this pattern lands exactly once in each ET window (18:00, 00:30, 07:00) in both summer and winter time. The job gates itself by ET, and a test checks this.
- **Volume:** mount one at `/app/data` (cache and constituent snapshots) and point `INTERNALS_OUTPUT_DIR` at it too. A vendor outage then never wipes history.
- **Restart policy:** Never (cron jobs must exit).

### Environment variables

| Variable | Purpose |
|---|---|
| `PRICE_PROVIDER` | `tiingo` (production), `massive`, `yfinance` (dev/private only), `fixture` |
| `TIINGO_API_KEY` | Tiingo token |
| `MASSIVE_API_KEY` / `POLYGON_API_KEY` | Massive (Polygon) key; `MASSIVE_BASE_URL` overrides the host |
| `LICENSE_TIER` | `dev`, `internal` or `display` (see below) |
| `MAY_DISPLAY_RAW_PRICES` | `true` only with a display licence that allows raw prices; ignored otherwise |
| `SUPABASE_URL` | `https://yxdridiekjhvaggymjki.supabase.co` |
| `SUPABASE_SERVICE_ROLE_KEY` | Railway variable only. Never in the dashboard, never in git, never pasted into chat |
| `SUPABASE_BUCKET` | default `internals` (create it in Supabase Storage as a **public** bucket) |
| `PUBLISH_DIR` | alternative to Supabase: copy the files into a static folder (R2/Pages sync) |
| `INTERNALS_CACHE_DIR`, `INTERNALS_CONSTITUENTS_DIR`, `INTERNALS_OUTPUT_DIR` | paths (defaults `data/cache`, `data/constituents`, `output`) |

Keys are read from the environment only (see `.env.example`). `.env` is git-ignored.

The dashboard reads the public URL `…/storage/v1/object/public/internals/internals_latest.json`. The latest file is uploaded with a 5-minute cache and dated files with one day.

## Licence tiers and the guard

| `LICENSE_TIER` | Meaning | Members dashboard |
|---|---|---|
| `dev` | yfinance or a personal key, for building and backfills | **refuses to render** |
| `internal` | a commercial/internal licence (staff use only) | **refuses to render** |
| `display` | a licence that allows redistribution and display to members | renders |

- The front end only draws charts when `meta.license_tier == "display"`, or when the page URL has `?internals_dev=1` (owner preview). Everyone else sees "TOFC Internals is in preview and not enabled for members yet."
- The flag is a convenience for Brandon's preview, not a security boundary. So **do not publish dev or internal files to a URL members can reach**. Use `--dry-run`, or a private `PUBLISH_DIR`, until the licence is display.
- Raw QQQ/SPY dollars are dropped from the published JSON unless the tier is display **and** `MAY_DISPLAY_RAW_PRICES=true`. The overlay uses the precomputed `rebased_3m/6m/1y` series instead. The schema test fails if raw prices leak.
- **Showing this to paying members requires a Tiingo (or equivalent) display/redistribution licence. A Commercial/internal plan is not enough.** Do not put Yahoo data on a members page.

## Method

**Breadth.** Each name gets one equal vote, using split-adjusted closes:

`breadth(U, t) = 100 × count(close > SMA_n) / count(valid)`

- The test is strictly greater than the SMA. n is 20 and 50.
- A name counts as valid when it has a close at t and a defined SMA. The SMA needs n sessions of history since the name's first print and at least 90% of the window present. An isolated missing print therefore doesn't void a name for 50 sessions.
- Missing or halted names drop out of both the numerator and the denominator.
- If fewer than 80% of a universe's members are valid, the cell is `null` and shows as an empty square, never as 0%.

**Rotation** (`open_zscore_approx_v1`, daily, benchmark SPY with QQQ as an alternative):

```
RS        = 100 × ln(P / P_benchmark)
Strength  = SMA3(100 + z(RS, 10))
Momentum  = SMA3(100 + z(Strength − Strength[t−5], 10))
```

A zero rolling stdev leaves that session undefined, which breaks the trail. The method doesn't match Bloomberg or StockCharts and doesn't claim to.

**Universes.** These are refreshed weekly and snapshotted in `data/constituents/`:

- The S&P 500 with GICS sectors, from `datasets/s-and-p-500-companies`.
- The Nasdaq-100, from Wikipedia's constituents table. Both GOOGL and GOOG count.

If a refresh fails, the job uses the last snapshot. Current constituents are applied historically (there is no point-in-time membership), and the UI says so. An optional State Street drift report lives in `constituents.ssga_drift_report`; it never blocks the job.

**Calendar.** The job uses `pandas_market_calendars` NYSE when it is installed. Otherwise it uses a built-in rule set that matches the NYSE schedule, including weekend observance and special closures. Half days stay in. The front end uses the same rules for the stale check.

## JSON

The schema is `internals.schema.json` (generated from `schema.py`). Validation also checks:

- array alignment with `sessions`;
- that `as_of_session` is the last session and an NYSE session;
- breadth values between 0 and 100 with one decimal;
- that raw prices are absent unless allowed.

Beyond the brief's sketch, the file adds:

- `meta.windows` (3M/6M/1Y start indices);
- `breadth.valid20/50` and `breadth.size`, for the "41 / 43 names" tooltip;
- `rotation.alt.QQQ`;
- `meta.calendar_engine`.

`net_premium` is `null` (v2 placeholder).

## Front end

These files are in `web/`:

- `internals.css`: all classes are prefixed `ti-`. It falls back to the dashboard's `--bg/--fg/--muted/--line/--panel` tokens, with accent `#8DE61E`.
- `internals.js`: `TOFCInternals.mount(el, { url })`. It covers the loading skeleton, the empty, stale-banner, preview and error states, tooltips clamped to the viewport, keyboard reading of the calendar (arrow keys, Home/End, with an aria-live readout), and toggle state remembered per viewer.
- `internals-dashboard.js`: glue for the SPA. It hides the nav item unless enabled or `?internals_dev=1`, and mounts on first show.
- `index.html`: standalone demo. `?src=` picks a JSON file.
- `dashboard-snippet.html`: the exact markup to paste (see below).

All dates are New York session dates, shown as `As of Wed 2 Dec 2026 (ET)`.

### Adding it to the dashboard

The dashboard routes `<button class="nl" data-view="X">` to `<section id="view-X">`. Paste the three blocks from `web/dashboard-snippet.html`:

1. A new **Market** group header and the TOFC Internals button, placed before the Learn group. While Internals is off, the Market header is hidden too.
2. `<section id="view-internals" aria-label="TOFC Internals" hidden><div data-internals-host></div></section>`.
3. `window.TOFC_INTERNALS = { url: "…/internals_latest.json", enabled: false }`, plus the CSS and JS. Inline them as `<style id="ti-style">` / `<script id="ti-script">` for the single-file build.

Keep `enabled: false` (like `BARS_ENABLED` and `NEWS_DISPLAY_LICENCE`) until the display licence is in place.

## Manual acceptance checklist

- [ ] The 3M/6M/1Y and 20-day/50-day toggles update the grid and the QQQ rebase without a reload.
- [ ] Hovering a red cluster under a rising QQQ line (the October story) shows the % and coverage, and the divergence reads clearly.
- [ ] Play steps the trails with arrowheads; Pause and the slider work.
- [ ] There is no orange in the chrome and no banned product names. Times are ET, and the accent is `#8DE61E`.
- [ ] Without `?internals_dev=1` and with a dev file, the page shows the preview message.
- [ ] On a phone, the layout stacks and the calendar scrolls sideways.

## v2 (not built)

Net Premium panel: a diverging bar of net call minus net put premium by ticker. A candidate feed is Unusual Whales `GET /api/stock/{ticker}/net-prem-ticks`, which needs its own redisplay licence check. Don't scrape flow websites. `net_premium` stays `null` in v1.

## Daily Game Plan levels (`today.yml`)

Every weekday at 06:30 ET a second job (`python -m tofc_internals.today`) reads the free delayed Cboe option
chains for NDX/NDXP and QQQ, models dealer gamma and publishes `today_latest.json` (+ `today_<date>.json`) to the
same public bucket. The members dashboard reads it for the Today card of the Daily Game Plan: magnet (biggest 0DTE
strike within 3% of price), gamma flip, call and put walls, all in NQ points (NQ/NDX ratio from Yahoo daily closes).
The day itself (status, windows, reasons) comes from the dashboard's own status data.

* Same secrets as the Internals job. Nothing to paste by hand any more.
* It never publishes an old Cboe file as today's (a later run retries) and skips non-sessions.
* "Run workflow" in the Actions tab: `force` builds outside 06:25 ET, `publish` off only prints the result.
* Context, not a signal: the usual public GEX convention (dealers long calls, short puts).
