"""Step 3: the confirm screen. Nothing is knowledge until the person confirms it.

The screen's logic lives in app/review.py and is tested here. The Streamlit view in
scripts/confirm_app.py is a thin layer over it and only has to compile.
"""
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import add_user, connect  # noqa: E402
from app.demo import run_week  # noqa: E402
from app.gaps import KEY_FIELDS, load_checklist  # noqa: E402
from app.llm import FixtureLLM  # noqa: E402
from app.models import (  # noqa: E402
    AccessPayload, DraftItem, ExtractionResponse, ItemStatus, PersonPayload,
)
from app.redaction import scan  # noqa: E402
from app.review import IDENTITY_FIELDS, ConfirmScreen, unsupported_fields  # noqa: E402
from app.service import CheckinService  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
USER = PERSONA["persona"]
WEEK1, WEEK2 = PERSONA["weeks"][0], PERSONA["weeks"][1]
CHECKLIST = load_checklist(PERSONA)
# A model that writes a field the person never said. Not staged in the data: this is
# the failure mode the unsupported-field flag exists to catch.
WRONG = {"topic_key": "person.code_review", "wrong_field": "best_time",
         "wrong_value": "merge yourself when nobody looks"}
SECRET_ANSWER = next(a["text"] for a in WEEK2["scripted_answers"] if "Winter2026!" in a["text"])
CLOCK = lambda: datetime(2026, 7, 6, 9, 0)  # noqa: E731


def make_svc(llm=None) -> CheckinService:
    con = connect()
    add_user(con, USER["user_id"], USER["name"], USER["role"], PERSONA["department"])
    return CheckinService(con, llm or FixtureLLM(), CLOCK, checklist=CHECKLIST)


@pytest.fixture()
def screen() -> ConfirmScreen:
    return ConfirmScreen(make_svc())


def ask_and_answer(screen, index=0, week=WEEK1):
    svc = screen.svc
    chk = svc.start_checkin(USER["user_id"], week["week_index"])
    s = week["scripted_answers"][index]
    q = svc.ask(chk, s["gap"], USER["role"])
    return svc.answer(chk, q, s["text"], USER["role"])


class OverReachingLLM:
    """A model that fills one field with something the answer does not support."""

    def __init__(self):
        self.inner = FixtureLLM()

    def phrase_question(self, req):
        return self.inner.phrase_question(req)

    def extract(self, req):
        resp = self.inner.extract(req)
        out = []
        for d in resp.items:
            if d.topic_key == WRONG["topic_key"]:
                payload = d.payload.model_copy(update={WRONG["wrong_field"]: WRONG["wrong_value"]})
                d = DraftItem(topic_key=d.topic_key, payload=payload, source_quote=d.source_quote,
                              confidence=d.confidence, missing_fields=d.missing_fields)
            out.append(d)
        return ExtractionResponse(items=out, substance_score=resp.substance_score,
                                  needs_followup=resp.needs_followup,
                                  followup_hint=resp.followup_hint)


# ---------------------------------------------------------------- what the person sees

def test_only_drafts_wait_for_review(screen):
    _, items = ask_and_answer(screen)
    assert [c.item_id for c in screen.pending(USER["user_id"])] == [i.id for i in items]
    screen.approve(items[0].id)
    assert screen.pending(USER["user_id"]) == []


def test_confirmed_and_rejected_items_never_come_back(screen):
    _, items = ask_and_answer(screen)
    screen.reject(items[0].id)
    assert screen.pending(USER["user_id"]) == []
    _, more = ask_and_answer(screen, index=1)
    assert [c.item_id for c in screen.pending(USER["user_id"])] == [i.id for i in more]


def test_card_shows_the_source_quote_and_the_answer_behind_it(screen):
    a, items = ask_and_answer(screen)
    card = screen.card(items[0].id)
    assert card.source_quote and card.source_quote in a.text
    assert card.answer_text == a.text
    assert card.question_text.endswith("?")


def test_card_shows_the_fields_in_model_order_without_the_discriminator(screen):
    _, items = ask_and_answer(screen)
    card = screen.card(items[0].id)
    expected = [f for f in AccessPayload.model_fields if f != "type"]
    assert [f.name for f in card.fields] == expected
    assert card.editable_fields == expected


def test_card_marks_empty_fields_and_missing_key_fields(screen):
    _, items = ask_and_answer(screen)
    card = screen.card(items[0].id)
    empty = {f.name for f in card.fields if f.is_empty}
    assert "renewal_date" in empty
    assert card.key_fields_missing == []  # who_grants was answered
    assert set(card.key_fields_missing) <= set(KEY_FIELDS[card.item_type])


def test_card_of_a_redacted_answer_says_so_and_carries_no_secret(screen):
    svc = screen.svc
    chk = svc.start_checkin(USER["user_id"], 2)
    q = svc.ask(chk, "resource.ci_pipeline", USER["role"])
    _, items = svc.answer(chk, q, SECRET_ANSWER, USER["role"])
    card = screen.card(items[0].id)
    assert card.answer_redacted is True and card.redaction_note
    assert "vault" in card.redaction_note.lower()
    assert "Winter2026!" not in card.model_dump_json()


def test_real_week_one_drafts_have_nothing_unsupported(screen):
    run_week(screen.svc, PERSONA, WEEK1, verbose=False, auto_approve=False)
    cards = screen.pending(USER["user_id"])
    assert len(cards) == len(WEEK1["scripted_answers"])
    assert all(c.unsupported_fields == [] for c in cards), [
        (c.topic_key, c.unsupported_fields) for c in cards]


def test_a_draft_that_contradicts_the_answer_is_flagged():
    screen = ConfirmScreen(make_svc(OverReachingLLM()))
    index = next(i for i, s in enumerate(WEEK1["scripted_answers"])
                 if s["gap"] == WRONG["topic_key"])
    _, items = ask_and_answer(screen, index=index)
    card = screen.card(items[0].id)
    assert card.unsupported_fields == [WRONG["wrong_field"]]
    flagged = next(f for f in card.fields if f.name == WRONG["wrong_field"])
    assert flagged.unsupported and flagged.value == WRONG["wrong_value"]


def test_unsupported_check_ignores_the_fields_that_only_name_the_thing():
    answer = "For flights to site you go through the travel coordinator."
    payload = PersonPayload(name_or_role="travel coordinator", topic="flights to site",
                            best_time="book on the day")
    assert unsupported_fields(payload, answer) == ["best_time"]
    assert set(IDENTITY_FIELDS) >= {"type", "system", "name", "name_or_role", "topic", "url"}


def test_unsupported_check_passes_what_the_person_actually_said():
    answer = "The platform team issues the card and it takes about a day."
    payload = AccessPayload(system="VPN access", who_grants="platform team",
                            typical_wait="about a day")
    assert unsupported_fields(payload, answer) == []


# ---------------------------------------------------------------- the person's decision

def test_approve_confirms_and_records_the_time_spent(screen):
    _, items = ask_and_answer(screen)
    item = screen.approve(items[0].id, seconds_on_item=6.5)
    assert item.status is ItemStatus.confirmed and item.last_confirmed == date(2026, 7, 6)
    row = screen.svc.con.execute(
        "select action, seconds_on_item from review_events where item_id=?",
        (item.id,)).fetchone()
    assert row["action"] == "approve" and row["seconds_on_item"] == 6.5


def test_edit_saves_the_persons_wording(screen):
    _, items = ask_and_answer(screen)
    item = screen.edit(items[0].id, {"typical_wait": "about a week"}, seconds_on_item=20.0)
    assert item.status is ItemStatus.confirmed and item.payload.typical_wait == "about a week"
    row = screen.svc.con.execute("select action, changed_fields from review_events where item_id=?",
                                 (item.id,)).fetchone()
    assert row["action"] == "edit" and json.loads(row["changed_fields"]) == ["typical_wait"]


def test_blank_edit_clears_a_field(screen):
    _, items = ask_and_answer(screen)
    item = screen.edit(items[0].id, {"typical_wait": "   "})
    assert item.payload.typical_wait is None
    assert json.loads(screen.svc.con.execute(
        "select changed_fields from review_events where item_id=?",
        (item.id,)).fetchone()["changed_fields"]) == ["typical_wait"]


def test_edit_that_changes_nothing_is_an_approval(screen):
    _, items = ask_and_answer(screen)
    card = screen.card(items[0].id)
    same = {f.name: f.value for f in card.fields if f.value is not None}
    item = screen.edit(items[0].id, same)
    assert item.status is ItemStatus.confirmed
    row = screen.svc.con.execute("select action, changed_fields from review_events where item_id=?",
                                 (item.id,)).fetchone()
    assert row["action"] == "approve" and json.loads(row["changed_fields"]) == []


def test_reject_never_becomes_knowledge(screen):
    _, items = ask_and_answer(screen)
    item = screen.reject(items[0].id, seconds_on_item=3.0)
    assert item.status is ItemStatus.rejected
    assert screen.svc.confirmed_items() == []


def test_an_unknown_field_cannot_be_smuggled_in(screen):
    _, items = ask_and_answer(screen)
    with pytest.raises(ValueError):
        screen.edit(items[0].id, {"password": "hunter2"})
    assert screen.card(items[0].id).status is ItemStatus.draft


def test_a_decided_item_cannot_be_decided_again(screen):
    _, items = ask_and_answer(screen)
    screen.approve(items[0].id)
    with pytest.raises(ValueError):
        screen.reject(items[0].id)


def test_progress_counts_what_the_person_has_done(screen):
    run_week(screen.svc, PERSONA, WEEK1, verbose=False, auto_approve=False)
    cards = screen.pending(USER["user_id"])
    before = screen.progress(USER["user_id"])
    assert before.pending == len(cards) and before.reviewed == 0 and before.done is False

    screen.approve(cards[0].item_id)
    screen.edit(cards[1].item_id, {"purpose": "change going to production"})
    screen.reject(cards[2].item_id)
    after = screen.progress(USER["user_id"])
    assert (after.pending, after.confirmed, after.edited, after.rejected) == (
        len(cards) - 3, 2, 1, 1)
    assert after.reviewed == 3 and after.done is False

    for c in cards[3:]:
        screen.approve(c.item_id)
    assert screen.progress(USER["user_id"]).done is True


def test_every_decision_is_audited(screen):
    run_week(screen.svc, PERSONA, WEEK1, verbose=False, auto_approve=False)
    cards = screen.pending(USER["user_id"])
    screen.approve(cards[0].item_id)
    screen.edit(cards[1].item_id, {"purpose": "change going to production"})
    screen.reject(cards[2].item_id)
    actions = [r["action"] for r in screen.svc.con.execute(
        "select action from audit_log where target_type='item' order by rowid")]
    assert actions.count("review_approve") == 1
    assert actions.count("review_edit") == 1
    assert actions.count("review_reject") == 1


# ---------------------------------------------------------------- the view

def test_run_week_can_leave_the_drafts_for_a_person_to_confirm(screen):
    run_week(screen.svc, PERSONA, WEEK1, verbose=False, auto_approve=False)
    assert screen.svc.confirmed_items() == []
    assert len(screen.pending(USER["user_id"])) == len(WEEK1["scripted_answers"])


def test_the_screen_works_from_another_thread():
    """Streamlit reruns the script on a new thread, holding the same connection."""
    from concurrent.futures import ThreadPoolExecutor
    screen = ConfirmScreen(make_svc())
    ask_and_answer(screen)
    with ThreadPoolExecutor(max_workers=1) as pool:
        cards = pool.submit(screen.pending, USER["user_id"]).result()
        assert cards
        item = pool.submit(screen.approve, cards[0].item_id).result()
    assert item.status is ItemStatus.confirmed


def test_streamlit_view_compiles():
    path = ROOT / "scripts" / "confirm_app.py"
    compile(path.read_text(), str(path), "exec")


def test_the_view_never_prints_a_raw_answer_without_the_redaction_check():
    """The screen shows card.answer_text, which the service already redacted."""
    source = (ROOT / "scripts" / "confirm_app.py").read_text()
    assert "scripted" not in source and "Winter2026" not in source
    assert scan(source).findings == []
