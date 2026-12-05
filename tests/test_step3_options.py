"""Answering by choosing, not typing.

A repeat question is mostly "the same as last time", and making someone retype that is
the manual work this tool is supposed to remove. So every question carries a small set of
options chosen by plain code, plus a comment box for anything the options do not cover.
Picking "same as usual" re-confirms what is already known: no typing, and no LLM call.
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
from app.gaps import load_checklist  # noqa: E402
from app.llm import FixtureLLM  # noqa: E402
from app.models import (  # noqa: E402
    AnswerOption, AnswerOutcome, Gap, GapReason, ItemStatus, PlannedQuestion, QuestionType,
)
from app.questions import FIRST_TIME_OPTIONS, REPEAT_OPTIONS, options_for  # noqa: E402
from app.service import CheckinService  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
USER = PERSONA["persona"]
WEEK1, WEEK2, WEEK3 = PERSONA["weeks"][0], PERSONA["weeks"][1], PERSONA["weeks"][2]
CHECKLIST = load_checklist(PERSONA)
WEEK1_DATE = date.fromisoformat(WEEK1["date"])
WEEK3_DATE = date.fromisoformat(WEEK3["date"])
HELPDESK_ANSWER = next(a["text"] for a in WEEK2["scripted_answers"]
                       if a["gap"] == "person.it_helpdesk")
SECRET_ANSWER = next(a["text"] for a in WEEK2["scripted_answers"] if "Winter2026!" in a["text"])


class Clock:
    def __init__(self, day: date):
        self.day = day

    def __call__(self) -> datetime:
        return datetime.combine(self.day, datetime.min.time().replace(hour=9))


class NoLLM:
    """Fails the test if the question flow reaches the model when it should not."""

    def __init__(self):
        self.inner = FixtureLLM()
        self.extract_calls = 0

    def phrase_question(self, req):
        return self.inner.phrase_question(req)

    def extract(self, req):
        self.extract_calls += 1
        return self.inner.extract(req)


@pytest.fixture()
def svc() -> CheckinService:
    con = connect()
    add_user(con, USER["user_id"], USER["name"], USER["role"], PERSONA["department"])
    return CheckinService(con, NoLLM(), Clock(WEEK1_DATE), checklist=CHECKLIST)


def week3_stale_question(svc, topic_key="access.source_repo"):
    """Week 1 confirmed, then week 3 asks about the same topic: a repeat question."""
    run_week(svc, PERSONA, WEEK1, verbose=False)
    svc.clock.day = WEEK3_DATE
    chk = svc.start_checkin(USER["user_id"], 3)
    planned = next(p for p in svc.plan_week(USER["user_id"], 3) if p.gap.topic_key == topic_key)
    assert planned.gap.reason is GapReason.stale
    return chk, svc.ask_planned(chk, planned, USER["role"])


def first_time_question(svc, topic_key="person.it_helpdesk"):
    chk = svc.start_checkin(USER["user_id"], 1)
    planned = PlannedQuestion(gap=Gap(topic_key=topic_key, reason=GapReason.missing, priority=3),
                              qtype=QuestionType.who_where)
    return chk, svc.ask_planned(chk, planned, USER["role"])


# ---------------------------------------------------------------- the option sets

def test_a_repeat_question_offers_same_almost_different_asked_and_not_this_week():
    keys = [o.key for o in options_for(Gap(topic_key="access.source_repo",
                                           reason=GapReason.stale, priority=5))]
    assert keys == ["same", "almost", "different", "asked", "not_this_week"]


def test_a_vague_item_is_also_a_repeat_question():
    gap = Gap(topic_key="person.code_review", reason=GapReason.vague, priority=4,
              missing_fields=["how_to_reach"])
    assert options_for(gap) == REPEAT_OPTIONS


def test_a_first_time_question_offers_shortcuts_but_expects_an_answer():
    for reason in (GapReason.missing, GapReason.new):
        options = options_for(Gap(topic_key="access.staging_env", reason=reason, priority=3))
        assert options == FIRST_TIME_OPTIONS
        assert [o.key for o in options] == ["asked", "not_yet", "dont_know"]
        assert "same" not in {o.key for o in options}


def test_a_followup_asks_for_the_detail_not_for_a_comparison():
    planned = PlannedQuestion(
        gap=Gap(topic_key="access.staging_env", reason=GapReason.vague, priority=3),
        qtype=QuestionType.who_where, is_followup=True, parent_question_id="q_1")
    assert options_for(planned) == FIRST_TIME_OPTIONS


def test_every_option_is_well_formed():
    for options in (REPEAT_OPTIONS, FIRST_TIME_OPTIONS):
        keys = [o.key for o in options]
        assert len(keys) == len(set(keys))
        for option in options:
            assert option.label and not option.label.endswith(".")
            assert isinstance(option.outcome, AnswerOutcome)
            if option.outcome is AnswerOutcome.detail:
                assert option.comment_prompt and option.comment_required
            else:
                assert not option.comment_required


def test_only_one_option_means_nothing_changed():
    assert [o.key for o in REPEAT_OPTIONS if o.outcome is AnswerOutcome.reconfirm] == ["same"]


def test_a_comment_can_always_be_added():
    for option in list(REPEAT_OPTIONS) + list(FIRST_TIME_OPTIONS):
        assert option.comment_prompt, option.key


# ---------------------------------------------------------------- the question carries them

def test_questions_are_stored_with_their_options(svc):
    _, q = week3_stale_question(svc)
    assert [o.key for o in q.options] == [o.key for o in REPEAT_OPTIONS]
    assert q.allow_free_text is True
    again = svc.get_question(q.id)
    assert [o.key for o in again.options] == [o.key for o in REPEAT_OPTIONS]
    assert again.text == q.text


def test_a_repeat_question_asks_how_it_went_this_time(svc):
    _, q = week3_stale_question(svc)
    assert q.text.endswith("?") and len(q.text) <= 240


def test_every_question_a_week_plans_has_options(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    for planned in svc.plan_week(USER["user_id"], 1, today=WEEK1_DATE):
        q = svc.ask_planned(chk, planned, USER["role"])
        assert q.options and q.allow_free_text


# ---------------------------------------------------------------- answering by choosing

def test_same_as_usual_reconfirms_without_typing_or_an_llm_call(svc):
    chk, q = week3_stale_question(svc)
    before = svc.llm.extract_calls
    result = svc.respond(chk, q, USER["role"], option_key="same")

    assert svc.llm.extract_calls == before, "nothing changed, so there is nothing to extract"
    assert result.outcome is AnswerOutcome.reconfirm
    assert result.items == []
    assert [i.topic_key for i in result.reconfirmed] == ["access.source_repo"]
    assert all(i.last_confirmed == WEEK3_DATE for i in result.reconfirmed)
    assert all(i.status is ItemStatus.confirmed for i in result.reconfirmed)


def test_same_as_usual_closes_the_stale_gap(svc):
    chk, q = week3_stale_question(svc)
    svc.respond(chk, q, USER["role"], option_key="same")
    stale = [g for g in svc.find_gaps(USER["user_id"], today=WEEK3_DATE)
             if g.topic_key == "access.source_repo"]
    assert stale == []


def test_reconfirming_does_not_create_a_second_item(svc):
    chk, q = week3_stale_question(svc)
    before = svc.con.execute("select count(*) from items").fetchone()[0]
    svc.respond(chk, q, USER["role"], option_key="same")
    assert svc.con.execute("select count(*) from items").fetchone()[0] == before


def test_a_reconfirm_is_recorded_as_the_persons_decision(svc):
    chk, q = week3_stale_question(svc)
    result = svc.respond(chk, q, USER["role"], option_key="same")
    item_id = result.reconfirmed[0].id
    actions = [r["action"] for r in svc.con.execute(
        "select action from audit_log where target_id=? order by rowid", (item_id,))]
    assert "reconfirm" in actions
    events = svc.con.execute(
        "select action, changed_fields from review_events where item_id=? order by rowid",
        (item_id,)).fetchall()
    assert events[-1]["action"] == "approve"
    assert json.loads(events[-1]["changed_fields"]) == []


def test_nothing_to_reconfirm_is_refused_rather_than_guessed(svc):
    chk, q = first_time_question(svc)
    with pytest.raises(ValueError):
        svc.respond(chk, q, USER["role"], option_key="same")
    assert svc.con.execute("select count(*) from answers").fetchone()[0] == 0


def test_a_comment_can_ride_along_with_same_as_usual(svc):
    chk, q = week3_stale_question(svc)
    before = svc.llm.extract_calls
    result = svc.respond(chk, q, USER["role"], option_key="same",
                         comment="Took 3 days again, same as before.")
    assert result.answer.text == "Took 3 days again, same as before."
    assert result.answer.option_key == "same"
    assert svc.llm.extract_calls == before, "a note is not a claim that something changed"


def test_the_option_label_is_stored_when_there_is_no_comment(svc):
    chk, q = week3_stale_question(svc)
    result = svc.respond(chk, q, USER["role"], option_key="same")
    same = next(o for o in REPEAT_OPTIONS if o.key == "same")
    assert result.answer.text == same.label and result.answer.option_key == "same"


# ---------------------------------------------------------------- answering with detail

def test_something_was_different_needs_the_detail(svc):
    chk, q = week3_stale_question(svc)
    before = svc.con.execute("select count(*) from answers").fetchone()[0]
    with pytest.raises(ValueError):
        svc.respond(chk, q, USER["role"], option_key="almost")
    with pytest.raises(ValueError):
        svc.respond(chk, q, USER["role"], option_key="almost", comment="   ")
    assert svc.con.execute("select count(*) from answers").fetchone()[0] == before


def test_a_detail_comment_becomes_drafts_the_person_confirms(svc):
    chk, q = first_time_question(svc)
    result = svc.respond(chk, q, USER["role"], option_key="asked", comment=HELPDESK_ANSWER)
    assert result.outcome is AnswerOutcome.detail
    assert svc.llm.extract_calls == 1
    assert [i.topic_key for i in result.items] == ["person.it_helpdesk"]
    assert all(i.status is ItemStatus.draft for i in result.items)
    assert result.answer.option_key == "asked"


def test_a_secret_in_a_comment_is_redacted_like_any_answer(svc):
    chk, q = first_time_question(svc, topic_key="resource.ci_pipeline")
    result = svc.respond(chk, q, USER["role"], option_key="asked", comment=SECRET_ANSWER)
    assert result.answer.redacted is True and "Winter2026!" not in result.answer.text
    assert "Winter2026!" not in "\n".join(svc.con.iterdump())


# ---------------------------------------------------------------- the rest

def test_not_this_week_records_the_answer_and_leaves_the_gap_open(svc):
    chk, q = week3_stale_question(svc)
    before = svc.llm.extract_calls
    result = svc.respond(chk, q, USER["role"], option_key="not_this_week")
    assert result.outcome is AnswerOutcome.skip
    assert result.items == [] and result.reconfirmed == []
    assert svc.llm.extract_calls == before
    still_there = [g for g in svc.find_gaps(USER["user_id"], today=WEEK3_DATE)
                   if g.topic_key == "access.source_repo"]
    assert still_there and still_there[0].reason is GapReason.stale


def test_dont_know_is_a_real_answer_not_an_empty_one(svc):
    chk, q = first_time_question(svc)
    result = svc.respond(chk, q, USER["role"], option_key="dont_know")
    assert result.answer.option_key == "dont_know"
    assert result.answer.text == next(o for o in FIRST_TIME_OPTIONS
                                      if o.key == "dont_know").label


def test_an_option_that_was_not_offered_is_refused(svc):
    chk, q = first_time_question(svc)
    with pytest.raises(ValueError):
        svc.respond(chk, q, USER["role"], option_key="same")
    with pytest.raises(ValueError):
        svc.respond(chk, q, USER["role"], option_key="made_up")


def test_typing_an_answer_still_works_with_no_option_chosen(svc):
    chk, q = first_time_question(svc)
    result = svc.respond(chk, q, USER["role"], text=HELPDESK_ANSWER)
    assert result.option_key is None and result.outcome is AnswerOutcome.detail
    assert [i.topic_key for i in result.items] == ["person.it_helpdesk"]


def test_an_empty_response_is_refused(svc):
    chk, q = first_time_question(svc)
    with pytest.raises(ValueError):
        svc.respond(chk, q, USER["role"])
    assert svc.con.execute("select count(*) from answers").fetchone()[0] == 0


def test_the_choice_is_written_to_the_audit_log(svc):
    chk, q = week3_stale_question(svc)
    svc.respond(chk, q, USER["role"], option_key="same")
    details = [r["detail"] for r in svc.con.execute(
        "select detail from audit_log where action='answer_option'")]
    assert details == ["same"]


def test_option_sets_are_not_shared_state():
    assert options_for(Gap(topic_key="a.b", reason=GapReason.stale, priority=3)) is not REPEAT_OPTIONS
    options = options_for(Gap(topic_key="a.b", reason=GapReason.stale, priority=3))
    options.append(AnswerOption(key="x", label="X", outcome=AnswerOutcome.skip,
                                comment_prompt="?"))
    assert len(REPEAT_OPTIONS) == 5


# ---------------------------------------------------------------- the week session

def test_week_session_leaves_this_weeks_questions_for_the_person():
    from app.demo import week_session
    svc, persona, chk = week_session(week_index=3)
    waiting = svc.unanswered(chk.id)
    assert [q.entry_id for q in waiting] == [e["id"] for e in WEEK3["work_log"]]
    assert svc.confirmed_items(), "weeks 1 and 2 were played and confirmed first"
    assert svc.con.execute("select count(*) from answers where checkin_id=?",
                           (chk.id,)).fetchone()[0] == 0


def test_a_week_session_asks_a_known_topic_as_a_repeat_question():
    """Week 3 repeats a procedure week 1 recorded, so it is asked as a repeat."""
    from app.demo import week_session
    from app.questions import WORK_REPEAT_OPTIONS
    svc, _, chk = week_session(week_index=3)
    q = next(q for q in svc.unanswered(chk.id) if q.entry_id == "W3-1")
    assert q.gap_reason is GapReason.repeat
    assert q.target_topic_key == "procedure.deploy_to_staging"
    assert [o.key for o in q.options] == [o.key for o in WORK_REPEAT_OPTIONS]


def test_the_first_week_has_no_repeat_questions():
    from app.demo import week_session
    from app.questions import WORK_NEW_OPTIONS
    svc, _, chk = week_session(week_index=1)
    for q in svc.unanswered(chk.id):
        assert q.gap_reason is GapReason.new
        assert [o.key for o in q.options] == [o.key for o in WORK_NEW_OPTIONS]


def test_the_demo_can_hand_over_james_own_words():
    from app.demo import demo_answer_for
    assert "platform lead" in demo_answer_for(
        PERSONA, 1, "access.source_repo")
    assert demo_answer_for(PERSONA, 1, "access.staging_env") is None


def test_one_click_answers_a_whole_repeat_week():
    """A line that repeats a known procedure costs one click, with no model call."""
    from app.demo import week_session
    svc, persona, chk = week_session(week_index=3)
    svc.llm = NoLLM()
    role = persona["persona"]["role"]
    reconfirmed = []
    for q in svc.unanswered(chk.id):
        if any(o.key == "as_usual" for o in q.options):
            reconfirmed += svc.respond(chk, q, role, option_key="as_usual").reconfirmed
    assert reconfirmed and svc.llm.extract_calls == 0
    assert all(i.last_confirmed == WEEK3_DATE for i in reconfirmed)


def test_a_repeat_question_can_show_what_we_already_hold(svc):
    from app.review import known_items
    chk, q = week3_stale_question(svc)
    known = known_items(svc, USER["user_id"], q.target_topic_key)
    assert [i.topic_key for i in known] == ["access.source_repo"]
    assert known[0].payload.who_grants == "the platform lead"
    assert known_items(svc, USER["user_id"], "access.staging_env") == []


def test_unreviewed_drafts_are_not_shown_as_known(svc):
    from app.review import known_items
    chk, q = first_time_question(svc)
    svc.respond(chk, q, USER["role"], option_key="asked", comment=HELPDESK_ANSWER)
    assert known_items(svc, USER["user_id"], "person.it_helpdesk") == []
