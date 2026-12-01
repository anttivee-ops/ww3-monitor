"""Claude scoring with a fake client (no API call)."""
import json
import sqlite3
from types import SimpleNamespace

from ww3monitor import llm_score, store


class FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        items = json.loads(kw["messages"][0]["content"])
        results = [{"id": it["id"], "relevant": "hockey" not in it["headline"].lower(),
                    "severity": 3, "theaters": ["russia_ukraine"], "reason": "test"} for it in items]
        return SimpleNamespace(
            stop_reason="end_turn", stop_details=None, model="fake-model",
            content=[SimpleNamespace(type="text", text=json.dumps({"results": results}))],
            usage=SimpleNamespace(input_tokens=100, output_tokens=50))


def test_score_updates_rows(tmp_path):
    db = store.connect(tmp_path / "t.db")
    for i, t in enumerate(["Missile strike on Kyiv", "Hockey team visits Kyiv"]):
        db.execute("INSERT INTO events(url,title,summary,published,day,theaters,severity,cues) "
                   "VALUES (?,?,?,?,?,?,?,?)", (f"u{i}", t, "", "2026-12-01T00:00:00", "2026-12-01", "[]", 1, "[]"))
    fake = FakeMessages()
    client = SimpleNamespace(beta=SimpleNamespace(messages=fake))
    stats = llm_score.score(db, client=client)
    assert stats["scored"] == 2 and stats["batches"] == 1
    call = fake.calls[0]
    assert call["output_config"]["effort"] == "low"
    assert call["output_config"]["format"]["type"] == "json_schema"
    rows = db.execute("SELECT title, llm_relevant, llm_severity, llm_model FROM events ORDER BY id").fetchall()
    assert rows[0][1:] == (1, 3, "fake-model") and rows[1][1] == 0
    assert llm_score.score(db, client=client)["scored"] == 0  # already scored rows are skipped


def test_schema_and_prompt_cover_all_theaters():
    enum = llm_score.SCHEMA["properties"]["results"]["items"]["properties"]["theaters"]["items"]["enum"]
    assert set(enum) == set(llm_score.THEATERS)
    assert all(k in llm_score.SYSTEM for k in llm_score.THEATERS)


def test_no_key_keeps_keyword_scores(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    db = sqlite3.connect(":memory:")
    db.executescript(store.SCHEMA)
    assert llm_score.score(db)["scored"] == 0
