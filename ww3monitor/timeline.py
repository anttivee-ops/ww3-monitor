"""Aggregate stored data into the dashboard's timeline.json.

Series (frequency, severity, heat, trend) come from GDELT coded events.
The headline list comes from RSS items scored by keyword rules.
"""
import json
import statistics
from datetime import datetime, timedelta, timezone

from .config import EVENT_TIER_LABEL, EVENT_TIER_WEIGHT, SEVERITY_LABEL, THEATERS
from .gdelt_events import describe, migrate


def build(db, days: int = 90) -> dict:
    migrate(db)
    from .verify import ensure_columns as ensure_verify_columns
    ensure_verify_columns(db)
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=days - 1)
    day_list = [(start + timedelta(days=i)).isoformat() for i in range(days)]

    totals = {d: (n, c) for d, n, c in db.execute(
        "SELECT day, events, conflict FROM gdelt_totals WHERE day >= ?", (start.isoformat(),))}
    daily = {}
    for row in db.execute("SELECT theater, day, t1, t2, t3, t4, claims, heat, goldstein, articles "
                          "FROM gdelt_daily WHERE day >= ?", (start.isoformat(),)):
        daily[(row[0], row[1])] = row[2:]

    # Severity 5 comes only from headlines Claude rated critical (relevant ones).
    week_ago = (end - timedelta(days=7)).isoformat()
    critical = {t: 0 for t in THEATERS}
    for (lth,) in db.execute("SELECT llm_theaters FROM events WHERE llm_severity = 5 AND llm_relevant = 1 "
                             "AND day >= ?", (week_ago,)):
        for t in json.loads(lth or "[]"):
            if t in critical:
                critical[t] += 1

    series, trend = {}, {}
    for t in THEATERS:
        rows = []
        for d in day_list:
            t1, t2, t3, t4, claims, heat, gold, arts = daily.get((t, d), (0, 0, 0, 0, 0, 0.0, 0.0, 0))
            tiers = [t1, t2, t3, t4]
            n = sum(tiers)
            total = totals.get(d, (0, 0))[0]
            rows.append({
                "day": d, "events": n, "by_sev": tiers, "heat": round(heat, 1),
                "violent": t3 + t4,
                "claims": claims,  # CAMEO 20x atrocity claims: shown, not scored
                "goldstein": round(gold / n, 2) if n else None,
                # share of all GDELT events that day, so slow news days don't look like de-escalation
                "share": round(1000 * n / total, 2) if total else None,
                "has_data": d in totals,
            })
        series[t] = rows
        # Trend uses complete days only: today's partial day would read as a drop.
        covered = [r for r in rows if r["has_data"] and r["day"] < end.isoformat()]
        heat = [r["heat"] for r in covered]
        last7 = sum(heat[-7:])
        base = heat[-37:-7]
        baseline = statistics.median(base) * 7 if len(base) >= 14 and any(base) else None
        ratio = round(last7 / baseline, 2) if baseline else None
        max_tier = 0
        for r in covered[-7:]:
            # Need several reports before a tier counts as "reached" (single miscoded rows are common)
            for i in range(3, -1, -1):
                if r["by_sev"][i] >= 3:
                    max_tier = max(max_tier, i + 1)
                    break
        trend[t] = {
            "heat_7d": round(last7, 1), "baseline_7d": round(baseline, 1) if baseline else None,
            "ratio": ratio,
            "direction": None if ratio is None else ("rising" if ratio >= 1.25 else "falling" if ratio <= 0.8 else "steady"),
            "max_sev_7d": max_tier,
            "critical_headlines_7d": critical[t],
        }

    # Events Claude found miscoded (or not violent) are dropped; verified ones carry its summary.
    top = []
    for t, d, u, tier, code, a1, a2, loc, arts, verdict, summary, vtier, vloc in db.execute(
            "SELECT theater, day, url, tier, code, actor1, actor2, location, articles, "
            "v_verdict, v_summary, v_tier, v_location FROM gdelt_top WHERE day >= ? "
            "ORDER BY articles DESC, tier DESC, day DESC", ((end - timedelta(days=30)).isoformat(),)):
        if verdict == "miscoded" or (verdict in ("confirmed", "partly") and vtier == 0):
            continue
        checked = verdict in ("confirmed", "partly")
        top.append({
            "theater": t, "day": d, "url": u, "articles": arts,
            "severity": vtier if checked and vtier else tier,
            "what": describe(code), "actor1": a1, "actor2": a2,
            "location": (vloc or loc) if checked else loc,
            "verdict": verdict or "pending", "summary": summary if checked else None,
        })
    top_hidden = db.execute("SELECT COUNT(DISTINCT url) FROM gdelt_top WHERE day >= ? AND "
                            "(v_verdict = 'miscoded' OR (v_verdict IN ('confirmed','partly') AND v_tier = 0))",
                            ((end - timedelta(days=30)).isoformat(),)).fetchone()[0]

    # Claude's score wins where present; items it judged irrelevant are left out.
    headlines = []
    for (d, p, ti, u, s, th, sev, c, rel, lsev, lth, reason) in db.execute(
            "SELECT day, published, title, url, source, theaters, severity, cues, "
            "llm_relevant, llm_severity, llm_theaters, llm_reason FROM events "
            "WHERE day >= ? AND (llm_relevant IS NULL OR llm_relevant = 1) "
            "ORDER BY published DESC LIMIT 400", ((end - timedelta(days=30)).isoformat(),)):
        scored = lsev is not None
        headlines.append({
            "day": d, "published": p, "title": ti, "url": u, "source": s,
            "theaters": (json.loads(lth) or json.loads(th)) if scored else json.loads(th),
            "severity": lsev if scored else sev,
            "cues": [reason] if scored and reason else json.loads(c),
            "scored_by": "claude" if scored else "keywords",
        })
    llm_counts = db.execute("SELECT COUNT(llm_severity), COUNT(*) FROM events").fetchone()

    run = db.execute("SELECT ts, added, errors FROM runs ORDER BY ts DESC LIMIT 1").fetchone()
    files = dict(db.execute("SELECT status, COUNT(*) FROM gdelt_files GROUP BY status").fetchall())
    covered_days = [d for d in day_list if d in totals]

    return {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "last_run": {"ts": run[0], "added": run[1], "errors": json.loads(run[2] or "{}")} if run else None,
        "coverage": {"files_ok": files.get("ok", 0), "files_missing": files.get("missing", 0),
                     "first_day": covered_days[0] if covered_days else None,
                     "days_with_data": len(covered_days),
                     "events_coded": sum(n for n, _ in totals.values())},
        "total_events": sum(r["events"] for rows in series.values() for r in rows),
        "theaters": {k: v["label"] for k, v in THEATERS.items()},
        "severity_labels": EVENT_TIER_LABEL, "severity_weights": EVENT_TIER_WEIGHT,
        "headline_labels": SEVERITY_LABEL,
        "headlines_scored_by_claude": llm_counts[0], "headlines_total": llm_counts[1],
        "days": day_list, "series": series, "trend": trend,
        "top_events": top, "top_events_hidden": top_hidden, "headlines": headlines,
    }
