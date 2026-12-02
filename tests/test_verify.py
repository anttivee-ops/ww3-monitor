"""Event verification with a fake article fetcher and fake Claude client (no network)."""
import json
from datetime import date
from types import SimpleNamespace

from ww3monitor import gdelt_events as g
from ww3monitor import store, timeline, verify

TODAY = date.today().isoformat()


class FakeMessages:
    def __init__(self, verdicts):
        self.verdicts, self.calls = verdicts, []

    def create(self, **kw):
        self.calls.append(kw)
        items = json.loads(kw["messages"][0]["content"])
        results = []
        for it in items:
            v, tier = self.verdicts[it["url"]]
            results.append({"id": it["id"], "verdict": v, "summary": f"checked {it['url']}" if v != "miscoded" else "",
                            "tier": tier, "location": "Kyiv, Ukraine"})
        return SimpleNamespace(stop_reason="end_turn", stop_details=None, model="fake-model",
                               content=[SimpleNamespace(type="text", text=json.dumps({"results": results}))],
                               usage=SimpleNamespace(input_tokens=10, output_tokens=5))


def setup(tmp_path):
    db = store.connect(tmp_path / "t.db")
    g.migrate(db)
    rows = [("russia_ukraine", "http://a", 4, "195", 90), ("russia_ukraine", "http://b", 4, "192", 80),
            ("iran_israel", "http://c", 3, "193", 70), ("iran_israel", "http://d", 3, "193", 60)]
    for t, url, tier, code, arts in rows:
        db.execute("INSERT INTO gdelt_top VALUES (?,?,?,?,?,?,?,?,?)",
                   (t, TODAY, url, tier, code, "Russia", "Ukraine", "Moscow, Russia", arts))
    db.commit()
    return db


def test_verify_and_dashboard_output(tmp_path):
    db = setup(tmp_path)
    fake = FakeMessages({"http://a": ("confirmed", 4), "http://b": ("miscoded", 0), "http://c": ("partly", 3)})
    texts = {"http://a": "text", "http://b": "text", "http://c": "text", "http://d": ""}  # d unreachable
    client = SimpleNamespace(beta=SimpleNamespace(messages=fake))
    stats = verify.verify(db, client=client, fetch=lambda u: texts[u])
    assert stats["verified"] == 3 and stats["miscoded"] == 1 and stats["unfetched"] == 1
    sent = [it["url"] for call in fake.calls for it in json.loads(call["messages"][0]["content"])]
    assert "http://d" not in sent  # no API call for an article we couldn't fetch
    assert fake.calls[0]["output_config"]["format"]["type"] == "json_schema"

    out = timeline.build(db)
    by_url = {e["url"]: e for e in out["top_events"]}
    assert "http://b" not in by_url and out["top_events_hidden"] == 1
    assert by_url["http://a"]["summary"] == "checked http://a" and by_url["http://a"]["verdict"] == "confirmed"
    assert by_url["http://c"]["location"] == "Kyiv, Ukraine"
    assert by_url["http://d"]["verdict"] == "unverifiable" and by_url["http://d"]["summary"] is None

    assert verify.verify(db, client=client, fetch=lambda u: texts[u])["verified"] == 0  # once only


def test_article_text_parser():
    p = verify._Text()
    p.feed('<html><head><title>Strike hits depot</title><meta property="og:description" content="Missiles hit a depot.">'
           '<script>var x=1;</script></head><body><nav>Menu</nav><p>Five people were killed.</p></body></html>')
    assert "Strike hits depot" in p.parts and "Five people were killed." in p.parts
    assert p.meta == ["Missiles hit a depot."] and "var x=1;" not in p.parts


def test_ingest_merge_works_after_verify_columns(tmp_path):
    """Regression: verification columns on gdelt_top must not break GDELT inserts."""
    db = setup(tmp_path)
    verify.ensure_columns(db)
    res = {"daily": {("korea", TODAY): [1, 0, 1, 0, 0, 2.0, -5.0, 3]}, "totals": {TODAY: [10, 2]},
           "top": {("korea", TODAY, "http://new"): (3, "193", "A", "B", "Pyongyang", 3)}}
    g._merge(db, res)
    assert db.execute("SELECT articles FROM gdelt_top WHERE url='http://new'").fetchone() == (3,)
