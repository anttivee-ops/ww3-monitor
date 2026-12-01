"""Alert evaluation with synthetic timeline data (not real events)."""
import json
from datetime import datetime, timezone

from ww3monitor import alerts, store

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def data(ratio, base=100.0):
    return {"theaters": {"korea": "Korean Peninsula"}, "severity_labels": {"4": "Heavy weapons"},
            "trend": {"korea": {"ratio": ratio, "baseline_7d": base, "heat_7d": base * ratio, "max_sev_7d": 4}}}


def db_with(tmp_path, rows):
    db = store.connect(tmp_path / "t.db")
    for url, published, sev in rows:
        db.execute("INSERT INTO events(url,title,source,published,day,theaters,severity,cues,"
                   "llm_relevant,llm_severity,llm_theaters,llm_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                   (url, "Synthetic headline", "Test", published, published[:10], "[]", 3, "[]",
                    1, sev, json.dumps(["korea"]), "synthetic reason"))
    return db


def test_rising_alerts_once_with_hysteresis(tmp_path):
    db = db_with(tmp_path, [])
    a, st = alerts.evaluate(data(1.6), db, {}, NOW)
    assert [x["kind"] for x in a] == ["rising"]
    assert alerts.evaluate(data(1.6), db, st, NOW)[0] == []      # still rising: no repeat
    a, st = alerts.evaluate(data(1.15), db, st, NOW)               # between reset and rise: stays armed-off
    assert a == [] and st["rising"] == ["korea"]
    a, st = alerts.evaluate(data(1.0), db, st, NOW)                # below reset: re-arms
    assert st["rising"] == []
    assert len(alerts.evaluate(data(1.3), db, st, NOW)[0]) == 1


def test_small_baseline_ignored(tmp_path):
    assert alerts.evaluate(data(3.0, base=10), db_with(tmp_path, []), {}, NOW)[0] == []


def test_severity5_recent_only_and_once(tmp_path):
    db = db_with(tmp_path, [("u-new", "2026-12-01T08:00:00+00:00", 5),
                            ("u-old", "2026-11-20T08:00:00+00:00", 5),
                            ("u-four", "2026-12-01T09:00:00+00:00", 4)])
    a, st = alerts.evaluate(data(1.0), db, {}, NOW)
    assert [x["key"] for x in a] == ["u-new"]
    assert alerts.evaluate(data(1.0), db, st, NOW)[0] == []


def test_run_saves_state_only_after_notify(tmp_path):
    db = db_with(tmp_path, [])
    path = tmp_path / "state.json"
    sent = []
    alerts.run(data(1.6), db, path, notify=lambda t, b: sent.append((t, b)))
    assert len(sent) == 1 and "Korean Peninsula" in sent[0][0]
    assert json.loads(path.read_text())["rising"] == ["korea"]

    path2 = tmp_path / "state2.json"
    def fail(t, b):
        raise RuntimeError("gh failed")
    try:
        alerts.run(data(1.6), db, path2, notify=fail)
    except RuntimeError:
        pass
    assert not path2.exists()  # nothing recorded, so it retries next run
