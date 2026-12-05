"""Step 1 checks: contracts compile, SQL loads, persona data is internally consistent."""
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import models as m  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())


def test_sql_schema_loads():
    con = sqlite3.connect(":memory:")
    con.executescript((ROOT / "app" / "schema.sql").read_text())
    tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    assert {"users", "checkins", "questions", "answers", "items", "review_events", "audit_log"} <= tables


def test_item_roundtrip_all_types():
    now = datetime(2026, 7, 6, 9, 0)
    payloads = [
        m.AccessPayload(system="Case system", who_grants="supervisor"),
        m.ResourcePayload(name="eCourts", url="https://example.invalid"),
        m.PersonPayload(name_or_role="listings officer", topic="interpreters"),
    ]
    for p, t in zip(payloads, ["access", "resource", "person"]):
        item = m.Item(id="i1", owner_id="u_james", item_type=t, topic_key=f"{t}.x",
                      payload=p, source_answer_id="a1", source_quote="q", created_at=now)
        again = m.Item.model_validate_json(item.model_dump_json())
        assert again.payload.type == t


def test_llm_schemas_export():
    out = ROOT / "data" / "schemas"
    out.mkdir(exist_ok=True)
    for name in ["QuestionRequest", "QuestionResponse", "ExtractionRequest",
                 "ExtractionResponse", "KBQuestion", "KBAnswer", "SecretScanResult"]:
        schema = getattr(m, name).model_json_schema()
        assert schema["type"] == "object"
        (out / f"{name}.schema.json").write_text(json.dumps(schema, indent=2))


def test_persona_has_ten_unique_planted_facts():
    facts = PERSONA["planted_facts"]
    assert len(facts) == 10
    assert len({f["id"] for f in facts}) == 10
    assert len({f["topic_key"] for f in facts}) == 10


def test_fact_topics_exist_in_checklist_and_types_match():
    checklist = {c["topic_key"] for c in PERSONA["role_checklist"]}
    for f in PERSONA["planted_facts"]:
        assert f["topic_key"] in checklist, f["id"]
        assert f["topic_key"].split(".")[0] == f["type"], f["id"]


def test_each_fact_is_recoverable_from_its_scripted_answer():
    """Every keyword of a planted fact must appear in the scripted answer for its topic and week."""
    weeks = {w["week_index"]: w for w in PERSONA["weeks"]}
    for f in PERSONA["planted_facts"]:
        answers = [a for a in weeks[f["first_week"]]["scripted_answers"] if a["gap"] == f["topic_key"]]
        assert answers, f"{f['id']} has no scripted answer in week {f['first_week']}"
        text = answers[0]["text"].lower()
        missing = [k for k in f["keywords"] if k.lower() not in text]
        assert not missing, f"{f['id']} keywords missing from answer: {missing}"


def test_questions_per_week_matches_scripted_answers():
    for w in PERSONA["weeks"]:
        assert PERSONA["expected_questions_per_week"][str(w["week_index"])] == len(w["scripted_answers"])


def test_questions_shrink_overall():
    qs = [PERSONA["expected_questions_per_week"][str(i)] for i in (1, 2, 3, 4)]
    assert qs[0] > qs[-1]


def test_secret_appears_only_in_week_2_and_only_as_test_data():
    hits = [w["week_index"] for w in PERSONA["weeks"]
            for a in w["scripted_answers"] if "Winter2026!" in a["text"]]
    assert hits == [2]
    for s in PERSONA["secret_test_strings"]["must_redact"]:
        assert any(s in a["text"] for w in PERSONA["weeks"] for a in w["scripted_answers"])


def test_successor_qa_covers_answered_and_dont_know():
    qa = PERSONA["successor_qa"]
    kinds = {q["expect"] for q in qa}
    assert kinds == {"answered", "dont_know"}
    fact_ids = {f["id"] for f in PERSONA["planted_facts"]}
    for q in qa:
        if q["expect"] == "answered":
            assert q["cites_fact"] in fact_ids


def test_planted_wrong_draft_points_at_a_real_fact():
    topics = {f["topic_key"] for f in PERSONA["planted_facts"]}
    for w in PERSONA["weeks"]:
        for p in w["planted_wrong_drafts"]:
            assert p["topic_key"] in topics
            assert p["wrong_value"] != p["truth_value"]


def test_week3_stale_case_is_real():
    """Week 3 re-asks access.planning_software, which was first confirmed in week 1 (>90 days earlier)."""
    from datetime import date
    d1 = date.fromisoformat(PERSONA["weeks"][0]["date"])
    d3 = date.fromisoformat(PERSONA["weeks"][2]["date"])
    review = next(c for c in PERSONA["role_checklist"] if c["topic_key"] == "access.planning_software")["review_after_days"]
    assert (d3 - d1).days > review
