"""Score headlines with Claude: relevance, severity 1-5, theaters, and a short reason.

Runs only when ANTHROPIC_API_KEY (or another credential the SDK can find) is
available; otherwise the keyword scores from classify.py stay in place.
Headlines are sent in batches and each row is scored once.
"""
import json
import os

from .config import SEVERITY_LABEL, THEATERS

MODEL = os.environ.get("WW3_CLAUDE_MODEL", "claude-opus-5-5")
BATCH = 40

SYSTEM = f"""You rate news headlines for a geopolitical escalation monitor that tracks these theaters:
{chr(10).join(f"- {k}: {v['label']}" for k, v in THEATERS.items())}

For each headline (with its feed summary, if any), decide:

relevant: true only if the item reports a new security development in a tracked theater: military action,
an attack, casualties, a threat or ultimatum, mobilisation or deployment, sanctions, a weapons or nuclear
development, or a diplomatic step on war and peace (talks, ceasefire, deal, collapse of talks).
false for features, human-interest stories, analysis or opinion that reports no new event, sport, culture,
domestic politics with no security angle, and running statistics (e.g. cumulative losses since 2022).

severity, judged on the event the item reports, not on background it mentions:
1 {SEVERITY_LABEL[1]}: diplomacy, talks, ceasefire progress, aid, routine statements.
2 {SEVERITY_LABEL[2]}: threats, warnings, drills, deployments, sanctions, weapons tests, nuclear rhetoric.
3 {SEVERITY_LABEL[3]}: strikes, shelling, clashes, drone or missile attacks with limited impact, deaths under ~50.
4 {SEVERITY_LABEL[4]}: large missile or drone barrages, attacks on capitals or critical infrastructure,
  strikes on nuclear sites, mobilisation, blockades, assassination of senior figures, 50+ killed,
  a new state directly entering a conflict.
5 {SEVERITY_LABEL[5]}: nuclear use, NATO Article 5 invoked, direct war between major powers, attack on
  US or NATO forces by a state, mass-casualty attack with hundreds killed.
Give irrelevant items the severity of what they mention, but at most 2.

theaters: every tracked theater the item concerns (may be empty if irrelevant).
reason: at most 12 words naming the event that drove the rating.

Return one result per input id."""

SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "relevant": {"type": "boolean"},
                    "severity": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
                    "theaters": {"type": "array", "items": {"type": "string", "enum": list(THEATERS)}},
                    "reason": {"type": "string"},
                },
                "required": ["id", "relevant", "severity", "theaters", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}

COLUMNS = {"llm_relevant": "INTEGER", "llm_severity": "INTEGER", "llm_theaters": "TEXT",
           "llm_reason": "TEXT", "llm_model": "TEXT"}


def ensure_columns(db):
    have = {r[1] for r in db.execute("PRAGMA table_info(events)")}
    for name, typ in COLUMNS.items():
        if name not in have:
            db.execute(f"ALTER TABLE events ADD COLUMN {name} {typ}")


def available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def _score_batch(client, rows):
    lines = [{"id": i, "headline": t, "summary": (s or "")[:300]} for i, t, s in rows]
    response = client.beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        messages=[{"role": "user", "content": json.dumps(lines, ensure_ascii=False)}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        # If the model declines for policy reasons, the API retries on its default fallback model.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"declined: {response.stop_details.category if response.stop_details else 'unknown'}")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("output hit max_tokens")
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)["results"], response.model, response.usage


def score(db, limit: int = 400, client=None) -> dict:
    """Score up to `limit` headlines that have no Claude score yet, newest first."""
    ensure_columns(db)
    stats = {"scored": 0, "batches": 0, "errors": 0, "input_tokens": 0, "output_tokens": 0}
    if client is None and not available():
        print("claude scoring: no ANTHROPIC_API_KEY; keeping keyword scores")
        return stats
    import anthropic  # only needed when scoring actually runs

    client = client or anthropic.Anthropic()
    todo = db.execute("SELECT id, title, summary FROM events WHERE llm_severity IS NULL "
                      "ORDER BY published DESC LIMIT ?", (limit,)).fetchall()
    for i in range(0, len(todo), BATCH):
        rows = todo[i:i + BATCH]
        try:
            results, model, usage = _score_batch(client, rows)
        except anthropic.RateLimitError:
            print("claude scoring: rate limited; the rest waits for the next run")
            break
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            print(f"claude scoring: credential rejected ({e.status_code}); stopping")
            stats["errors"] += 1
            break
        except (anthropic.APIStatusError, anthropic.APIConnectionError, RuntimeError, ValueError, StopIteration) as e:
            print(f"  ! claude batch failed: {str(e)[:200]}")
            stats["errors"] += 1
            continue
        ids = {r[0] for r in rows}
        for r in results:
            if r["id"] not in ids:
                continue
            db.execute("UPDATE events SET llm_relevant=?, llm_severity=?, llm_theaters=?, llm_reason=?, llm_model=? "
                       "WHERE id=?", (int(r["relevant"]), r["severity"], json.dumps(r["theaters"]),
                                      r["reason"][:200], model, r["id"]))
            stats["scored"] += 1
        db.commit()
        stats["batches"] += 1
        stats["input_tokens"] += usage.input_tokens
        stats["output_tokens"] += usage.output_tokens
    print(f"claude scoring ({MODEL}): {stats['scored']} headlines in {stats['batches']} batches, "
          f"{stats['errors']} failed batches, {stats['input_tokens']:,} in / {stats['output_tokens']:,} out tokens")
    return stats
