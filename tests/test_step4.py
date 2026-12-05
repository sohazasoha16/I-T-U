"""Step 4: the weekly report, the knowledge update, and measuring real review.

The report is what the person gets back for answering: their week, written up, plus what
the guide learned. Plain code builds it from stored rows only - no LLM, no invented numbers.

There are no deliberately wrong drafts. What is measured instead is real: when the AI
writes a field the person's answer does not back up, that draft is flagged at the moment
it is drafted, and the report says how many of those the person actually changed.
"""
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import add_user, connect  # noqa: E402
from app.demo import run_week, week_session  # noqa: E402
from app.gaps import load_checklist  # noqa: E402
from app.llm import FixtureLLM  # noqa: E402
from app.metrics import coverage, facts_recovered, one_click_answers, review_quality  # noqa: E402
from app.models import DraftItem, ExtractionResponse, ItemStatus  # noqa: E402
from app.report import build_report, render_markdown  # noqa: E402
from app.review import ConfirmScreen  # noqa: E402
from app.service import CheckinService  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
USER = PERSONA["persona"]
WEEK1, WEEK2, WEEK3 = PERSONA["weeks"][0], PERSONA["weeks"][1], PERSONA["weeks"][2]
CHECKLIST = load_checklist(PERSONA)
WEEK1_DATE = date.fromisoformat(WEEK1["date"])
SECRET_ANSWER = next(a["text"] for a in WEEK2["scripted_answers"] if "Winter2026!" in a["text"])
OVERREACH_TOPIC = "person.code_review"
OVERREACH_FIELD = "best_time"
OVERREACH_VALUE = "merge yourself when nobody looks"


class Clock:
    def __init__(self, day: date):
        self.day = day

    def __call__(self) -> datetime:
        return datetime.combine(self.day, datetime.min.time().replace(hour=9))


class OverReachingLLM:
    """A model that writes one field the person never said. Not planted on purpose:
    this is the failure mode the flag exists to catch."""

    def __init__(self):
        self.inner = FixtureLLM()

    def phrase_question(self, req):
        return self.inner.phrase_question(req)

    def extract(self, req):
        resp = self.inner.extract(req)
        items = []
        for d in resp.items:
            if d.topic_key == OVERREACH_TOPIC:
                d = DraftItem(topic_key=d.topic_key,
                              payload=d.payload.model_copy(
                                  update={OVERREACH_FIELD: OVERREACH_VALUE}),
                              source_quote=d.source_quote, confidence=d.confidence,
                              missing_fields=d.missing_fields)
            items.append(d)
        return ExtractionResponse(items=items, substance_score=resp.substance_score,
                                  needs_followup=resp.needs_followup,
                                  followup_hint=resp.followup_hint)


def make_svc(llm=None) -> CheckinService:
    con = connect()
    add_user(con, USER["user_id"], USER["name"], USER["role"], PERSONA["department"])
    return CheckinService(con, llm or FixtureLLM(), Clock(WEEK1_DATE), checklist=CHECKLIST)


@pytest.fixture()
def svc() -> CheckinService:
    return make_svc()


def answer_topic(svc, chk, topic_key, week=WEEK1):
    scripted = next(a for a in week["scripted_answers"] if a["gap"] == topic_key)
    q = svc.ask(chk, topic_key, USER["role"])
    return svc.answer(chk, q, scripted["text"], USER["role"])


# ---------------------------------------------------------------- flagging real over-reach

def test_a_draft_that_goes_beyond_the_answer_is_flagged_when_it_is_drafted():
    svc = make_svc(OverReachingLLM())
    chk = svc.start_checkin(USER["user_id"], 1)
    _, items = answer_topic(svc, chk, OVERREACH_TOPIC)
    assert items[0].unsupported_at_draft is True
    assert svc.get_item(items[0].id).unsupported_at_draft is True


def test_an_honest_draft_is_not_flagged(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    for scripted in WEEK1["scripted_answers"]:
        _, items = answer_topic(svc, chk, scripted["gap"])
        assert all(i.unsupported_at_draft is False for i in items), scripted["gap"]


def test_the_confirm_screen_shows_the_same_flag():
    svc = make_svc(OverReachingLLM())
    screen = ConfirmScreen(svc)
    chk = svc.start_checkin(USER["user_id"], 1)
    _, items = answer_topic(svc, chk, OVERREACH_TOPIC)
    assert screen.card(items[0].id).unsupported_fields == [OVERREACH_FIELD]


def test_the_flag_is_carried_onto_the_review(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    _, honest = answer_topic(svc, chk, "access.source_repo")
    svc.review(honest[0].id, "approve")
    assert svc.con.execute("select was_flagged from review_events where item_id=?",
                           (honest[0].id,)).fetchone()["was_flagged"] == 0

    loose = make_svc(OverReachingLLM())
    chk2 = loose.start_checkin(USER["user_id"], 1)
    _, items = answer_topic(loose, chk2, OVERREACH_TOPIC)
    loose.review(items[0].id, "edit", edits={OVERREACH_FIELD: "raise the pull request"})
    row = loose.con.execute("select was_flagged, action from review_events where item_id=?",
                            (items[0].id,)).fetchone()
    assert row["was_flagged"] == 1 and row["action"] == "edit"


# ---------------------------------------------------------------- metrics

def test_review_quality_counts_what_the_person_actually_did(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    for scripted in WEEK1["scripted_answers"][:3]:
        answer_topic(svc, chk, scripted["gap"])
    cards = ConfirmScreen(svc).pending(USER["user_id"])
    svc.review(cards[0].item_id, "approve")
    svc.review(cards[1].item_id, "edit", edits={"known_catch": "only this release"})
    svc.review(cards[2].item_id, "reject")

    quality = review_quality(svc.con)
    assert (quality.reviewed, quality.approved, quality.edited, quality.rejected) == (3, 1, 1, 1)
    assert quality.changed == 2


def test_review_quality_counts_flagged_drafts_the_person_changed():
    svc = make_svc(OverReachingLLM())
    chk = svc.start_checkin(USER["user_id"], 1)
    _, items = answer_topic(svc, chk, OVERREACH_TOPIC)
    svc.review(items[0].id, "edit", edits={OVERREACH_FIELD: "raise the pull request"})
    quality = review_quality(svc.con)
    assert (quality.flagged, quality.flagged_changed) == (1, 1)
    assert quality.flagged_catch_rate == 1.0


def test_approving_a_flagged_draft_unchanged_is_counted():
    svc = make_svc(OverReachingLLM())
    chk = svc.start_checkin(USER["user_id"], 1)
    _, items = answer_topic(svc, chk, OVERREACH_TOPIC)
    svc.review(items[0].id, "approve")
    quality = review_quality(svc.con)
    assert (quality.flagged, quality.flagged_changed) == (1, 0)
    assert quality.flagged_catch_rate == 0.0


def test_no_rate_is_invented_when_nothing_was_flagged(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    _, items = answer_topic(svc, chk, "access.source_repo")
    svc.review(items[0].id, "approve")
    quality = review_quality(svc.con)
    assert quality.flagged == 0 and quality.flagged_catch_rate is None


def test_coverage_counts_confirmed_checklist_topics(svc):
    before = coverage(svc.confirmed_items(), CHECKLIST)
    assert (before.covered, before.total) == (0, len(CHECKLIST))
    run_week(svc, PERSONA, WEEK1, verbose=False)
    after = coverage(svc.confirmed_items(), CHECKLIST)
    assert after.covered == len(WEEK1["scripted_answers"]) and after.total == len(CHECKLIST)
    assert 0 < after.fraction < 1


def test_one_click_answers_are_counted():
    svc, _, chk = week_session(week_index=3)
    for q in svc.unanswered(chk.id):
        if any(o.key == "as_usual" for o in q.options):
            svc.respond(chk, q, USER["role"], option_key="as_usual")
            break
    assert one_click_answers(svc.con, chk.id) == 1


def test_a_typed_answer_is_not_a_one_click_answer(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    answer_topic(svc, chk, "access.source_repo")
    assert one_click_answers(svc.con, chk.id) == 0


# ---------------------------------------------------------------- the weekly report

def asked_week_one(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    for scripted in WEEK1["scripted_answers"]:
        q = svc.ask(chk, scripted["gap"], USER["role"])
        svc.answer(chk, q, scripted["text"], USER["role"])
    return chk


def test_the_report_counts_the_week(svc):
    chk = asked_week_one(svc)
    for card in ConfirmScreen(svc).pending(USER["user_id"]):
        svc.review(card.item_id, "approve")
    report = build_report(svc, chk)
    assert report.week_index == 1 and report.week_of == WEEK1_DATE
    assert report.owner_name == USER["name"]
    assert report.questions_asked == len(WEEK1["scripted_answers"])
    assert report.questions_answered == len(WEEK1["scripted_answers"])


def test_the_report_lists_what_the_guide_learned(svc):
    chk = asked_week_one(svc)
    screen = ConfirmScreen(svc)
    cards = screen.pending(USER["user_id"])
    screen.approve(cards[0].item_id)
    screen.edit(cards[1].item_id, {"known_catch": "only the current release branch"})
    screen.reject(cards[2].item_id)
    for card in cards[3:]:
        screen.approve(card.item_id)

    report = build_report(svc, chk)
    assert len(report.added) == len(cards) - 1
    assert [line.topic_key for line in report.edited] == [cards[1].topic_key]
    assert [line.topic_key for line in report.dropped] == [cards[2].topic_key]
    assert all(line.summary for line in report.added)


def test_the_report_shows_what_was_re_confirmed_without_typing():
    svc, persona, chk = week_session(week_index=3)
    role = persona["persona"]["role"]
    for q in svc.unanswered(chk.id):
        if any(o.key == "as_usual" for o in q.options):
            svc.respond(chk, q, role, option_key="as_usual")
    report = build_report(svc, chk)
    assert report.reconfirmed and report.added == []
    assert report.answered_in_one_click == len(report.reconfirmed)


def test_a_comment_on_a_reconfirm_is_kept_as_a_note():
    svc, persona, chk = week_session(week_index=3)
    role = persona["persona"]["role"]
    q = next(q for q in svc.unanswered(chk.id) if any(o.key == "as_usual" for o in q.options))
    svc.respond(chk, q, role, option_key="as_usual", comment="Took 2 days again.")
    report = build_report(svc, chk)
    assert "Took 2 days again." in report.notes


def test_the_report_says_what_is_still_open_and_why(svc):
    chk = asked_week_one(svc)
    for card in ConfirmScreen(svc).pending(USER["user_id"]):
        svc.review(card.item_id, "approve")
    report = build_report(svc, chk)
    asked = {a["gap"] for a in WEEK1["scripted_answers"]}
    labels = {c.label for c in CHECKLIST if c.topic_key not in asked}
    assert {o.label for o in report.still_open} == labels
    assert all(o.detail == "nothing recorded yet" for o in report.still_open)


def test_the_report_says_how_much_the_person_changed(svc):
    chk = asked_week_one(svc)
    screen = ConfirmScreen(svc)
    cards = screen.pending(USER["user_id"])
    screen.edit(cards[0].item_id, {"typical_wait": "three days"})
    for card in cards[1:]:
        screen.approve(card.item_id)
    report = build_report(svc, chk)
    assert report.review.reviewed == len(cards) and report.review.changed == 1
    assert "changed 1 of" in render_markdown(report)


def test_the_report_mentions_flagged_drafts_only_when_there_were_some(svc):
    chk = asked_week_one(svc)
    for card in ConfirmScreen(svc).pending(USER["user_id"]):
        svc.review(card.item_id, "approve")
    assert "went beyond" not in render_markdown(build_report(svc, chk))

    loose = make_svc(OverReachingLLM())
    chk2 = loose.start_checkin(USER["user_id"], 1)
    _, items = answer_topic(loose, chk2, OVERREACH_TOPIC)
    loose.review(items[0].id, "edit", edits={OVERREACH_FIELD: "raise the pull request"})
    text = render_markdown(build_report(loose, chk2))
    assert "went beyond" in text and "you changed 1" in text.lower()


def test_an_empty_week_reports_honestly(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    report = build_report(svc, chk)
    assert report.questions_asked == 0 and report.added == []
    assert report.review.reviewed == 0
    assert "nothing" in render_markdown(report).lower()


def test_the_report_reads_as_markdown(svc):
    chk = asked_week_one(svc)
    for card in ConfirmScreen(svc).pending(USER["user_id"]):
        svc.review(card.item_id, "approve")
    text = render_markdown(build_report(svc, chk))
    assert text.startswith("# ")
    assert USER["name"] in text and "Week 1" in text
    for heading in ["Added to the guide", "Still open"]:
        assert f"## {heading}" in text


def test_the_report_never_carries_a_secret(svc):
    chk = svc.start_checkin(USER["user_id"], 2)
    q = svc.ask(chk, "resource.ci_pipeline", USER["role"])
    _, items = svc.answer(chk, q, SECRET_ANSWER, USER["role"])
    svc.review(items[0].id, "approve")
    report = build_report(svc, chk)
    assert "Winter2026!" not in report.model_dump_json()
    assert "Winter2026!" not in render_markdown(report)


# ---------------------------------------------------------------- the scripted demo

def test_the_scripted_week_recovers_its_facts_and_flags_nothing(svc):
    run_week(svc, PERSONA, WEEK1, verbose=False)
    assert facts_recovered(svc.confirmed_items(), PERSONA["planted_facts"]) == {
        "F1", "F2", "F3", "F4", "F5"}
    assert review_quality(svc.con).flagged == 0
