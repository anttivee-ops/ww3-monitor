# Conflict Escalation Monitor

Collects news on geopolitical flashpoints, scores each item for severity, and builds a daily
timeline of how often things happen and how bad they are.

**Theaters:** Iran/Israel/Gulf · Russia/Ukraine · NATO/Russia · China/Taiwan/SCS · Korean Peninsula · India/Pakistan
(edit `ww3monitor/config.py` to add more).

## Method
**Timeline (frequency and severity): GDELT 2.0 event files.** Every 15 minutes GDELT publishes
all events it has machine-coded from world news as a static file. Each event has a CAMEO code
(what happened), a QuadClass (cooperation, verbal conflict or material conflict), a Goldstein score
(-10 to +10), actor countries and a location. These are plain downloads with no search-API rate
limit, so history backfills freely. Only daily aggregates per theater are stored, plus the
8 most-reported violent events per theater and day.

Events are assigned to theaters by location and actors (`THEATER_RULES` in `config.py`), and to
tiers by CAMEO code:

| Tier | Label | CAMEO codes | Heat weight |
|---|---|---|---|
| 4 | Heavy weapons | 183 bombings, 186 assassination, 192 occupation, 194 artillery/tanks, 195 air strikes | 3 |
| 3 | Armed violence | other 18x assault, 19x fighting | 1 |
| 2 | Threats & coercion | 13 threaten, 15 force posture, 16 sanctions, 17 coerce | 0.3 |
| 1 | Verbal conflict | 10-12, 14 demand, disapprove, reject, protest | 0.1 |

CAMEO 20x ("unconventional mass violence": ethnic cleansing, mass killing, WMD) is counted
separately as *atrocity claims*, shown in tooltips but kept out of heat, trends and the top-events
table. In news-coded data these codes mostly record accusations and statements, not new events.
Severity 5 on the dashboard comes only from headlines Claude rates critical.

**Heat** is the daily sum of event weight × (1 + log2(articles reporting the event)), so widely
covered events count more. The **trend** compares the last 7 days of heat with 7 × the median daily
heat over the previous 30 days: ≥1.25× is *rising*, ≤0.8× is *falling*. A tier counts as reached
in the last 7 days only when at least 3 events of that tier occurred on one day, because single
miscoded rows are common.

**Headlines: RSS** from BBC, Al Jazeera, Guardian, NYT, DW, France 24, Kyiv Independent and
Defense News, tagged by keyword and given a rough 1-5 keyword severity (`SEVERITY_RULES`).

## Run it
```bash
python -m ww3monitor collect                            # newest GDELT files (15 min budget) + RSS
python -m ww3monitor collect --days 90 --max-minutes 60 # catch up on 90 days of history
python -m ww3monitor rescore                            # re-apply headline rules after editing config.py
python -m http.server                    # open http://localhost:8000 for the dashboard
python -m pytest tests
```
Python 3.10+. `pip install -r requirements.txt` adds the `anthropic` SDK, used only for headline scoring.

## Claude headline scoring (optional)
With an `ANTHROPIC_API_KEY`, each run sends new headlines to Claude in batches of 40. For each one it
returns whether it reports a real security development, a 1-5 severity judged on the event itself
(not background it mentions), the theaters involved and a short reason. Irrelevant items are hidden
from the dashboard, and each headline is scored once. Without a key, keyword scores are used.

- Add the key as a repository secret named `ANTHROPIC_API_KEY` (Settings → Secrets and variables → Actions).
- The model defaults to `claude-opus-5-5` at low effort. To change it, set a repository *variable*
  `WW3_CLAUDE_MODEL`, for example `claude-haiku-5-5` for the cheapest option.
- `python -m ww3monitor score --limit 1000` scores the backlog locally.

## Event verification (optional, uses the same key)
GDELT gets actors, event types and locations wrong fairly often. Each run, Claude checks up to 30
of the events the dashboard can show (the 25 most-reported overall and per theater, last 30 days)
that it hasn't checked yet. The runner fetches each source article, and Claude compares it with the
coded event, returning a verdict (confirmed, partly, miscoded or unverifiable), a one-line summary of
what actually happened, the right tier (3, 4, or 0 for not violent) and the real location.
- Confirmed and partly-right events show Claude's summary and location, marked "verified".
- Miscoded or non-violent events are hidden from the table.
- Events whose article can't be fetched (paywalls, bot blocking) are marked unverifiable, with no API call.
- Heat and trends are unchanged: they aggregate thousands of events a day, where single
  miscodings matter little.

`python -m ww3monitor verify --limit 30` runs it by hand. Article text is untrusted, so the
prompt tells Claude to treat it only as evidence.

## Alerts
After each run, `python -m ww3monitor alerts` opens a GitHub issue (label `alert`) when there is
something new. GitHub emails repo watchers about new issues, so you get an email.
- **Rising trend:** a theater's 7-day heat reaches 1.25× its baseline (the dashboard's "rising").
  It re-arms only after falling below 1.1×, and theaters with a baseline under 50 are skipped as too noisy.
- **Severity 5:** a headline Claude rates 5 and relevant, published in the last 48 hours. Each alerts once.

All new alerts from one run go into a single issue. Thresholds are in `config.py` (`ALERT_*`),
and what has already alerted is in `data/alerts_state.json`. Use `--dry-run` to preview without
creating an issue.

## Automating it
`.github/workflows/collect.yml` runs every 3 hours. Each run downloads GDELT files newest-first
for up to 20 minutes and records which ones it has done, so the 90-day history fills over the
first several runs and later runs only fetch what's new. Data is committed to `data/` and the GitHub
Pages dashboard (`index.html`) updates from it.

## Limitations
- GDELT is machine-coded: expect duplicates, miscoded events and wrong locations. Read trends against each theater's own
  baseline, not absolute counts or single events.
- Counts reflect news coverage as well as events on the ground.
- Headline severity is keyword-based and coarse unless Claude scoring is on.
