"""Step 2: walking skeleton. Question, answer, draft, review, save."""
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import add_user, connect  # noqa: E402
from app.demo import run_week  # noqa: E402
from app.llm import FixtureLLM, MissingFixture, cache_key  # noqa: E402
from app.metrics import facts_recovered, questions_per_week  # noqa: E402
from app.models import ExtractionRequest, ItemStatus  # noqa: E402
from app.service import CheckinService  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
USER = PERSONA["persona"]
WEEK1 = PERSONA["weeks"][0]
CLOCK = lambda: datetime(2026, 7, 6, 9, 0)  # noqa: E731


@pytest.fixture()
def svc():
    con = connect()
    add_user(con, USER["user_id"], USER["name"], USER["role"], PERSONA["department"])
    return CheckinService(con, FixtureLLM(), CLOCK)


def first_answer(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    s = WEEK1["scripted_answers"][0]
    q = svc.ask(chk, s["gap"], USER["role"])
    a, items = svc.answer(chk, q, s["text"], USER["role"])
    return chk, q, a, items


def count(svc, table, where=""):
    return svc.con.execute(f"select count(*) from {table} {where}").fetchone()[0]


def test_every_non_secret_scripted_answer_has_a_fixture():
    llm = FixtureLLM()
    for w in PERSONA["weeks"]:
        for a in w["scripted_answers"]:
            if "Winter2026!" in a["text"]:
                continue
            llm.extract(ExtractionRequest(role="r", question_text="q", answer_text=a["text"]))


def test_missing_fixture_raises_instead_of_inventing():
    with pytest.raises(MissingFixture):
        FixtureLLM().extract(ExtractionRequest(role="r", question_text="q", answer_text="unknown"))


def test_cache_key_ignores_case_and_spacing():
    assert cache_key("Hello   World") == cache_key("hello world")


def test_questions_are_short_and_specific(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    for topic in ["access.camp_room", "resource.blast_schedule", "person.it_helpdesk"]:
        q = svc.ask(chk, topic, USER["role"])
        assert 10 < len(q.text) <= 240 and q.text.endswith("?")


def test_answer_creates_drafts_not_knowledge(svc):
    _, _, _, items = first_answer(svc)
    assert items and all(i.status == ItemStatus.draft for i in items)
    assert svc.confirmed_items() == []


def test_source_quote_is_verbatim_from_the_answer(svc):
    _, _, a, items = first_answer(svc)
    assert all(i.source_quote in a.text for i in items)


def test_approve_confirms_and_stamps_date(svc):
    _, _, _, items = first_answer(svc)
    item = svc.review(items[0].id, "approve", seconds_on_item=4.2)
    assert item.status == ItemStatus.confirmed and item.last_confirmed == date(2026, 7, 6)
    assert [i.id for i in svc.confirmed_items()] == [item.id]
    assert count(svc, "review_events", "where action='approve'") == 1


def test_edit_changes_payload_and_records_fields(svc):
    _, _, _, items = first_answer(svc)
    item = svc.review(items[0].id, "edit", edits={"typical_wait": "4 days"})
    assert item.payload.typical_wait == "4 days"
    assert svc.get_item(item.id).payload.typical_wait == "4 days"
    ev = svc.con.execute("select changed_fields from review_events").fetchone()
    assert json.loads(ev["changed_fields"]) == ["typical_wait"]


def test_edit_with_unknown_field_is_rejected_safely(svc):
    _, _, _, items = first_answer(svc)
    with pytest.raises(ValueError):
        svc.review(items[0].id, "edit", edits={"password": "hunter2"})
    assert svc.get_item(items[0].id).status == ItemStatus.draft


def test_reject_never_becomes_knowledge(svc):
    _, _, _, items = first_answer(svc)
    svc.review(items[0].id, "reject")
    assert svc.confirmed_items() == []
    assert svc.get_item(items[0].id).status == ItemStatus.rejected


def test_cannot_review_twice(svc):
    _, _, _, items = first_answer(svc)
    svc.review(items[0].id, "approve")
    with pytest.raises(ValueError):
        svc.review(items[0].id, "reject")


def test_audit_log_records_the_whole_flow(svc):
    chk, _, _, items = first_answer(svc)
    svc.review(items[0].id, "approve")
    svc.finish_checkin(chk)
    actions = [r["action"] for r in svc.con.execute("select action from audit_log order by rowid")]
    assert actions == ["start_checkin", "draft_item", "review_approve", "finish_checkin"]


def test_week1_end_to_end_recovers_first_five_facts(svc):
    run_week(svc, PERSONA, WEEK1, verbose=False)
    got = facts_recovered(svc.confirmed_items(), PERSONA["planted_facts"])
    assert got == {"F1", "F2", "F3", "F4", "F5"}
    assert questions_per_week(svc.con) == {1: 5}


def test_unreviewed_drafts_do_not_count_as_recovered(svc):
    first_answer(svc)
    assert facts_recovered(svc.confirmed_items(), PERSONA["planted_facts"]) == set()


def test_no_item_claims_more_than_the_answer_said(svc):
    """Every non-required payload value must be mostly covered by the answer text."""
    import re
    run_week(svc, PERSONA, WEEK1, verbose=False)
    words = lambda t: {w for w in re.findall(r"\w+", t.lower()) if len(w) >= 3}  # noqa: E731
    for it in svc.confirmed_items():
        answer = svc.con.execute("select text from answers where id=?",
                                 (it.source_answer_id,)).fetchone()["text"]
        for k, v in it.payload.model_dump(exclude_none=True).items():
            if k in ("type", "system", "name", "name_or_role", "topic", "url"):
                continue
            need = words(str(v))
            assert not need or len(need & words(answer)) / len(need) >= 0.6, (it.topic_key, k, v)
