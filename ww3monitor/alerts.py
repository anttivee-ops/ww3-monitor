"""Alerts: open a GitHub issue when a theater's trend turns rising or a headline is rated 5.

State lives in data/alerts_state.json so each condition alerts once:
- a theater alerts when its 7-day heat ratio reaches ALERT_RISE_RATIO, and re-arms
  only after the ratio falls below ALERT_RESET_RATIO (no flapping around the line);
- each severity-5 headline (Claude-rated, relevant, recent) alerts once by URL.
State is saved only after the issue was created, so a failed notification retries next run.
"""
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import (ALERT_HEADLINE_MAX_AGE_H, ALERT_MIN_BASELINE, ALERT_RESET_RATIO,
                     ALERT_RISE_RATIO)

DASHBOARD = "https://anttivee-ops.github.io/ww3-monitor/"


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {"rising": [], "headlines": []}


def evaluate(data: dict, db, state: dict, now: datetime | None = None):
    """Return (alerts, new_state). Each alert: {"kind", "key", "title", "body"}."""
    now = now or datetime.now(timezone.utc)
    alerts = []
    tier_label = {int(k): v for k, v in data["severity_labels"].items()}
    rising = set(state.get("rising", []))
    for t, tr in data["trend"].items():
        ratio, base = tr.get("ratio"), tr.get("baseline_7d") or 0
        label = data["theaters"][t]
        if ratio is None:
            continue
        if t not in rising and ratio >= ALERT_RISE_RATIO and base >= ALERT_MIN_BASELINE:
            rising.add(t)
            alerts.append({
                "kind": "rising", "key": t,
                "title": f"{label}: escalation heat rising ({ratio}× baseline)",
                "body": (f"**{label}**: 7-day heat {tr['heat_7d']:,} vs baseline {base:,} "
                         f"(**{ratio}×**). Worst tier reached in the last 7 days: {tr['max_sev_7d']} "
                         f"({tier_label.get(tr['max_sev_7d'], 'none')})."),
            })
        elif t in rising and ratio < ALERT_RESET_RATIO:
            rising.discard(t)  # re-arm

    seen = set(state.get("headlines", []))
    cutoff = (now - timedelta(hours=ALERT_HEADLINE_MAX_AGE_H)).isoformat()
    for url, title, source, published, reason, theaters in db.execute(
            "SELECT url, title, source, published, llm_reason, llm_theaters FROM events "
            "WHERE llm_severity = 5 AND llm_relevant = 1 AND published >= ? ORDER BY published", (cutoff,)):
        if url in seen:
            continue
        seen.add(url)
        names = ", ".join(data["theaters"].get(t, t) for t in json.loads(theaters or "[]"))
        alerts.append({
            "kind": "severity5", "key": url,
            "title": f"Severity 5: {reason or title}",
            "body": f"**[{title}]({url})** ({source}, {published[:16].replace('T', ' ')} UTC)\n"
                    f"{names} · Claude's reason: {reason}",
        })

    new_state = {"rising": sorted(rising), "headlines": sorted(seen)[-2000:]}
    return alerts, new_state


def issue(alerts: list[dict]) -> tuple[str, str]:
    alerts = sorted(alerts, key=lambda a: a["kind"] != "severity5")  # headlines lead the title
    first = alerts[0]["title"]
    title = first if len(alerts) == 1 else f"{first} (+{len(alerts) - 1} more)"
    sections = []
    for kind, heading in (("severity5", "Headlines rated severity 5 by Claude"), ("rising", "Rising trends")):
        items = [a["body"] for a in alerts if a["kind"] == kind]
        if items:
            sections.append(f"### {heading}\n\n" + "\n\n".join(f"- {b}" for b in items))
    body = "\n\n".join(sections) + (
        f"\n\n---\n[Dashboard]({DASHBOARD}) · Ratings are automated (Claude on headlines, GDELT for trends): "
        "check the sources before acting on them.")
    return title[:250], body


def gh_notify(title: str, body: str):
    subprocess.run(["gh", "label", "create", "alert", "--color", "d03b3b",
                    "--description", "Automated escalation alert", "--force"],
                   check=False, capture_output=True)
    subprocess.run(["gh", "issue", "create", "--title", title, "--body", body, "--label", "alert"],
                   check=True)


def run(data: dict, db, state_path: Path, notify=gh_notify, dry_run: bool = False) -> list[dict]:
    state = load_state(state_path)
    alerts, new_state = evaluate(data, db, state)
    if alerts:
        title, body = issue(alerts)
        print(f"alerts: {len(alerts)} new -> {title}")
        if dry_run:
            print(body)
            return alerts
        notify(title, body)
    else:
        print("alerts: nothing new")
    if not dry_run:
        state_path.write_text(json.dumps(new_state, indent=1))
    return alerts
