"""James writes his week in bullet points; the system asks about what he wrote.

This is the real shape of the check-in. Nothing is asked out of thin air: every question
comes from a line of his own log. A line we hold nothing for asks for the steps. A line
we already have a procedure for asks how it went THIS time - as usual, almost the same,
or a new way - and when something changed, one more question decides whether that becomes
how it works from now on or was a one-off.
"""
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import add_user, connect  # noqa: E402
from app.gaps import load_checklist  # noqa: E402
from app.llm import FixtureLLM  # noqa: E402
from app.models import (  # noqa: E402
    AnswerOutcome, EntryKind, GapReason, ItemStatus, ProcedurePayload, QuestionType,
    WorkLogEntry,
)
from app.questions import DECISION_OPTIONS, WORK_NEW_OPTIONS, WORK_REPEAT_OPTIONS  # noqa: E402
from app.service import CheckinService  # noqa: E402
from app.worklog import MATCH_THRESHOLD, entries_for_week, match_entry, match_entries  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
USER = PERSONA["persona"]
WEEKS = {w["week_index"]: w for w in PERSONA["weeks"]}
CHECKLIST = load_checklist(PERSONA)
DEPLOY = "procedure.deploy_to_staging"


class Clock:
    def __init__(self, day: date):
        self.day = day

    def __call__(self) -> datetime:
        return datetime.combine(self.day, datetime.min.time().replace(hour=9))


def make_svc(week_index: int = 1) -> CheckinService:
    con = connect()
    add_user(con, USER["user_id"], USER["name"], USER["role"], PERSONA["department"])
    day = date.fromisoformat(WEEKS[week_index]["date"])
    return CheckinService(con, FixtureLLM(), Clock(day), checklist=CHECKLIST)


@pytest.fixture()
def svc() -> CheckinService:
    return make_svc()


def entry(text: str, entry_id: str = "W0-1") -> WorkLogEntry:
    return WorkLogEntry(id=entry_id, text=text)


def deploy_item(svc, steps=("ran the test suite locally", "ran the deploy job for staging")):
    """A confirmed deploy procedure, as week 1 would leave it."""
    chk = svc.start_checkin(USER["user_id"], 1)
    log = entries_for_week(WEEKS[1])
    planned = svc.plan_week_from_log(USER["user_id"], log)
    question = next(p for p in planned if p.entry_id == "W1-1")
    q = svc.ask_planned(chk, question, USER["role"])
    scripted = next(e for e in WEEKS[1]["work_log"] if e["id"] == "W1-1")
    result = svc.respond(chk, q, USER["role"], text=scripted["answer"]["text"])
    return chk, svc.review(result.items[0].id, "approve")


# ---------------------------------------------------------------- the log itself

def test_every_week_has_a_bullet_log():
    for week in PERSONA["weeks"]:
        entries = entries_for_week(week)
        assert entries, week["week_index"]
        assert all(e.id and e.text for e in entries)
        assert all(len(e.text) < 200 for e in entries)


def test_the_log_is_what_james_did_not_a_questionnaire():
    texts = [e.text for w in PERSONA["weeks"] for e in entries_for_week(w)]
    assert not any(t.endswith("?") for t in texts)


# ---------------------------------------------------------------- matching

def test_a_line_we_hold_nothing_for_is_new(svc):
    match = match_entry(entry("Deployed the search service to staging."), [])
    assert match.kind is EntryKind.new and match.item_id is None


def test_a_line_that_repeats_a_recorded_procedure_matches_it(svc):
    _, item = deploy_item(svc)
    match = match_entry(entry("Deployed the search service to staging again."),
                        svc.confirmed_items())
    assert match.kind is EntryKind.repeat
    assert match.item_id == item.id and match.topic_key == DEPLOY
    assert match.score >= MATCH_THRESHOLD


def test_matching_copes_with_tense_and_case(svc):
    _, item = deploy_item(svc)
    for text in ["deploying the search service to staging",
                 "DEPLOYED THE PAYMENTS SERVICE TO STAGING",
                 "Deploy of the billing service to staging"]:
        assert match_entry(entry(text), svc.confirmed_items()).item_id == item.id, text


def test_an_unrelated_line_does_not_match(svc):
    _, _ = deploy_item(svc)
    for text in ["Booked my leave for December.",
                 "Sat in the sprint planning meeting.",
                 "Read the onboarding wiki."]:
        assert match_entry(entry(text), svc.confirmed_items()).kind is EntryKind.new, text


def test_only_confirmed_knowledge_can_be_matched(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    log = entries_for_week(WEEKS[1])
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"], log)
                   if p.entry_id == "W1-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[1]["work_log"] if e["id"] == "W1-1")
    svc.respond(chk, q, USER["role"], text=scripted["answer"]["text"])  # draft, not confirmed
    match = match_entry(entry("Deployed the search service to staging again."),
                        svc.confirmed_items())
    assert match.kind is EntryKind.new


def test_the_best_match_wins(svc):
    _, deploy = deploy_item(svc)
    items = svc.confirmed_items()
    match = match_entry(entry("Deployed the search service to staging again."), items)
    assert match.item_id == deploy.id


def test_the_persona_log_classifies_the_way_the_persona_says(svc):
    """Walk the four weeks, confirming as James would, and check new vs repeat."""
    seen: list[str] = []
    for index in (1, 2, 3, 4):
        week = WEEKS[index]
        svc.clock.day = date.fromisoformat(week["date"])
        for scripted in week["work_log"]:
            match = match_entry(entry(scripted["text"], scripted["id"]),
                                svc.confirmed_items())
            assert match.kind.value == scripted["expect"], scripted["id"]
            if scripted["expect"] == "repeat":
                assert match.topic_key == scripted["about"], scripted["id"]
            seen.append(scripted["id"])
        confirm_week(svc, week)
    assert len(seen) == sum(len(w["work_log"]) for w in PERSONA["weeks"])


def confirm_week(svc, week):
    """Answer every line of a week's log the way the persona scripts it."""
    chk = svc.start_checkin(USER["user_id"], week["week_index"])
    for planned in svc.plan_week_from_log(USER["user_id"], entries_for_week(week)):
        scripted = next(e for e in week["work_log"] if e["id"] == planned.entry_id)
        answer = scripted["answer"]
        q = svc.ask_planned(chk, planned, USER["role"])
        if answer.get("option") == "as_usual":
            svc.respond(chk, q, USER["role"], option_key="as_usual")
            continue
        if answer.get("option"):
            result = svc.respond(chk, q, USER["role"], option_key=answer["option"],
                                 comment=answer["text"])
        else:
            result = svc.respond(chk, q, USER["role"], text=answer["text"])
        if answer.get("decision"):
            follow = svc.decision_question(q)
            dq = svc.ask_planned(chk, follow, USER["role"])
            svc.respond(chk, dq, USER["role"], option_key=answer["decision"])
        for item in result.items:
            svc.review(item.id, "approve")
    svc.finish_checkin(chk)


# ---------------------------------------------------------------- the questions

def test_a_new_line_is_asked_for_its_steps(svc):
    planned = svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[1]))
    first = planned[0]
    assert first.entry_id == "W1-1" and first.gap.reason is GapReason.new
    chk = svc.start_checkin(USER["user_id"], 1)
    q = svc.ask_planned(chk, first, USER["role"])
    assert q.text.endswith("?") and q.entry_id == "W1-1"


def test_a_first_time_line_has_no_menu_just_a_box(svc):
    """Nothing to compare it to, so there is nothing to pick from: he writes it."""
    for planned in svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[1])):
        assert planned.allow_free_text is True
        assert planned.options == []


def test_only_a_line_we_know_about_offers_choices(svc):
    deploy_item(svc)
    new_line, repeat_line = None, None
    for planned in svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[2])):
        if planned.gap.reason is GapReason.repeat:
            repeat_line = planned
        else:
            new_line = planned
    assert repeat_line and new_line
    assert [o.key for o in repeat_line.options] == ["as_usual", "almost", "new_way"]
    assert new_line.options == []


def test_a_repeat_line_asks_how_it_went_this_time(svc):
    deploy_item(svc)
    planned = svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[2]))
    repeat = next(p for p in planned if p.entry_id == "W2-1")
    assert repeat.gap.reason is GapReason.repeat
    assert [o.key for o in repeat.options] == ["as_usual", "almost", "new_way"]
    assert repeat.allow_free_text is False, "a repeat is answered by picking one"
    assert repeat.options == WORK_REPEAT_OPTIONS
    chk = svc.start_checkin(USER["user_id"], 2)
    q = svc.ask_planned(chk, repeat, USER["role"])
    assert q.text.endswith("?") and len(q.text) <= 240


def test_one_question_per_line_in_the_order_he_wrote_them(svc):
    planned = svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[1]))
    assert [p.entry_id for p in planned] == [e["id"] for e in WEEKS[1]["work_log"]]


def test_every_log_question_can_be_phrased_offline(svc):
    for index in (1, 2, 3, 4):
        for planned in svc.plan_week_from_log(USER["user_id"],
                                              entries_for_week(WEEKS[index])):
            text = svc.llm.phrase_question(svc.question_request(planned, USER["role"],
                                                                index)).text
            assert 10 < len(text) <= 240 and text.endswith("?")


# ---------------------------------------------------------------- answering a repeat

def test_as_usual_reconfirms_the_procedure_with_no_typing(svc):
    _, item = deploy_item(svc)
    svc.clock.day = date.fromisoformat(WEEKS[2]["date"])
    chk = svc.start_checkin(USER["user_id"], 2)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[2]))
                   if p.entry_id == "W2-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    result = svc.respond(chk, q, USER["role"], option_key="as_usual")
    assert result.outcome is AnswerOutcome.reconfirm
    assert [i.id for i in result.reconfirmed] == [item.id]
    assert result.items == []
    assert svc.get_item(item.id).last_confirmed == date.fromisoformat(WEEKS[2]["date"])


def test_nothing_changed_means_no_decision_question(svc):
    _, item = deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 2)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[2]))
                   if p.entry_id == "W2-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    svc.respond(chk, q, USER["role"], option_key="as_usual")
    assert svc.decision_question(q) is None


def test_a_new_way_is_followed_by_the_replace_or_exception_question(svc):
    _, item = deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 3)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[3]))
                   if p.entry_id == "W3-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[3]["work_log"] if e["id"] == "W3-1")
    result = svc.respond(chk, q, USER["role"], option_key="new_way",
                         comment=scripted["answer"]["text"])
    assert result.items, "the new pipeline is drafted from his own words"

    follow = svc.decision_question(q)
    assert follow is not None and follow.is_followup
    assert [o.key for o in follow.options] == ["replace", "exception"]
    assert follow.options == DECISION_OPTIONS
    dq = svc.ask_planned(chk, follow, USER["role"])
    assert dq.parent_question_id == q.id and dq.text.endswith("?")


def test_almost_the_same_also_asks_the_decision(svc):
    _, item = deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 3)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[3]))
                   if p.entry_id == "W3-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[3]["work_log"] if e["id"] == "W3-1")
    svc.respond(chk, q, USER["role"], option_key="almost",
                comment=scripted["answer"]["text"])
    assert svc.decision_question(q) is not None


def test_a_repeat_line_has_to_be_answered_by_picking_one(svc):
    """No skip and no essay: the three choices are the whole menu."""
    _, item = deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 2)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[2]))
                   if p.entry_id == "W2-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    for refused in ("skip", "not_this_week"):
        with pytest.raises(ValueError):
            svc.respond(chk, q, USER["role"], option_key=refused)
    with pytest.raises(ValueError):
        svc.respond(chk, q, USER["role"], text="I will just write it out instead")


# ---------------------------------------------------------------- replace vs exception

def answer_new_way(svc, week_index, entry_id, decision):
    chk = svc.start_checkin(USER["user_id"], week_index)
    week = WEEKS[week_index]
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(week))
                   if p.entry_id == entry_id)
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in week["work_log"] if e["id"] == entry_id)
    result = svc.respond(chk, q, USER["role"], option_key="new_way",
                         comment=scripted["answer"]["text"])
    dq = svc.ask_planned(chk, svc.decision_question(q), USER["role"])
    decided = svc.respond(chk, dq, USER["role"], option_key=decision)
    return chk, result, decided


def test_replace_makes_the_new_pipeline_the_one_we_keep(svc):
    _, old = deploy_item(svc)
    svc.clock.day = date.fromisoformat(WEEKS[4]["date"])
    _, result, decided = answer_new_way(svc, 4, "W4-1", "replace")
    assert decided.outcome is AnswerOutcome.replace
    draft = result.items[0]
    assert svc.get_item(draft.id).replaces == old.id

    new_item = svc.review(draft.id, "approve")
    assert new_item.status is ItemStatus.confirmed
    assert svc.get_item(old.id).status is ItemStatus.superseded
    live = [i for i in svc.confirmed_items() if i.topic_key == DEPLOY]
    assert [i.id for i in live] == [new_item.id]
    assert "deploy.sh" in str(new_item.payload.steps)


def test_an_exception_keeps_the_old_pipeline(svc):
    _, old = deploy_item(svc)
    svc.clock.day = date.fromisoformat(WEEKS[3]["date"])
    _, result, decided = answer_new_way(svc, 3, "W3-1", "exception")
    assert decided.outcome is AnswerOutcome.exception
    draft = result.items[0]
    assert svc.get_item(draft.id).exception_to == old.id
    assert svc.get_item(draft.id).replaces is None

    svc.review(draft.id, "approve")
    assert svc.get_item(old.id).status is ItemStatus.confirmed
    assert [i.id for i in svc.exceptions_for(old.id)] == [draft.id]


def test_a_superseded_pipeline_is_no_longer_the_answer(svc):
    _, old = deploy_item(svc)
    _, result, _ = answer_new_way(svc, 4, "W4-1", "replace")
    svc.review(result.items[0].id, "approve")
    match = match_entry(entry("Deployed the billing service to staging."),
                        svc.confirmed_items())
    assert match.item_id != old.id
    assert svc.get_item(old.id).status is ItemStatus.superseded


def test_an_exception_is_not_mistaken_for_the_procedure(svc):
    _, old = deploy_item(svc)
    _, result, _ = answer_new_way(svc, 3, "W3-1", "exception")
    svc.review(result.items[0].id, "approve")
    match = match_entry(entry("Deployed the billing service to staging."),
                        svc.confirmed_items())
    assert match.item_id == old.id, "the main procedure answers, not the one-off"


def test_the_decision_cannot_be_invented(svc):
    deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 3)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[3]))
                   if p.entry_id == "W3-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[3]["work_log"] if e["id"] == "W3-1")
    svc.respond(chk, q, USER["role"], option_key="new_way",
                comment=scripted["answer"]["text"])
    dq = svc.ask_planned(chk, svc.decision_question(q), USER["role"])
    with pytest.raises(ValueError):
        svc.respond(chk, dq, USER["role"], option_key="as_usual")


# ---------------------------------------------------------------- the whole run

def test_four_weeks_from_the_log(svc):
    for index in (1, 2, 3, 4):
        week = WEEKS[index]
        svc.clock.day = date.fromisoformat(week["date"])
        confirm_week(svc, week)

    deploy = [i for i in svc.confirmed_items()
              if i.topic_key == DEPLOY and i.exception_to is None]
    assert len(deploy) == 1, "one live pipeline for deploying, not a pile of versions"
    assert "deploy.sh" in str(deploy[0].payload.steps), "week 4 replaced it"
    assert len(svc.exceptions_for(deploy[0].id)) + len(
        [i for i in svc.confirmed_items() if i.exception_to]) >= 1, "week 3 was a one-off"
    assert isinstance(deploy[0].payload, ProcedurePayload)


def test_the_repeats_cost_one_click(svc):
    from app.metrics import one_click_answers
    for index in (1, 2):
        week = WEEKS[index]
        svc.clock.day = date.fromisoformat(week["date"])
        confirm_week(svc, week)
    checkin_id = svc.con.execute(
        "select id from checkins where week_index = 2").fetchone()["id"]
    assert one_click_answers(svc.con, checkin_id) == 1


def test_procedures_are_a_real_item_type():
    payload = ProcedurePayload(name="Deploying a service to staging",
                               steps=["ran the tests", "ran the deploy job"])
    assert payload.type == "procedure"
    assert QuestionType.story  # the playbook still applies


# ---------------------------------------------------------------- the queue and the card

def test_the_decision_is_asked_right_after_the_line_it_is_about(svc):
    deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 3)
    for planned in svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[3])):
        svc.ask_planned(chk, planned, USER["role"])
    first = svc.unanswered(chk.id)[0]
    scripted = next(e for e in WEEKS[3]["work_log"] if e["id"] == first.entry_id)
    svc.respond(chk, first, USER["role"], option_key="new_way",
                comment=scripted["answer"]["text"])
    svc.ask_planned(chk, svc.decision_question(first), USER["role"])

    waiting = svc.unanswered(chk.id)
    assert waiting[0].is_followup and waiting[0].parent_question_id == first.id
    assert waiting[1].entry_id == "W3-2", "the next line waits its turn"


def test_a_procedure_card_shows_one_step_per_line(svc):
    from app.review import ConfirmScreen
    chk = svc.start_checkin(USER["user_id"], 1)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[1]))
                   if p.entry_id == "W1-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[1]["work_log"] if e["id"] == "W1-1")
    result = svc.respond(chk, q, USER["role"], text=scripted["answer"]["text"])
    card = ConfirmScreen(svc).card(result.items[0].id)
    steps = next(f for f in card.fields if f.name == "steps")
    assert steps.is_list and steps.value.splitlines() == scripted["truth"]["steps"]


def test_steps_can_be_edited_as_a_block_of_lines(svc):
    from app.review import ConfirmScreen
    screen = ConfirmScreen(svc)
    chk = svc.start_checkin(USER["user_id"], 1)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[1]))
                   if p.entry_id == "W1-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[1]["work_log"] if e["id"] == "W1-1")
    result = svc.respond(chk, q, USER["role"], text=scripted["answer"]["text"])
    item = screen.edit(result.items[0].id,
                       {"steps": "ran the tests\n  \nran the deploy job\n"})
    assert item.payload.steps == ["ran the tests", "ran the deploy job"]


def test_an_unchanged_block_of_steps_is_still_an_approval(svc):
    from app.review import ConfirmScreen
    screen = ConfirmScreen(svc)
    chk = svc.start_checkin(USER["user_id"], 1)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[1]))
                   if p.entry_id == "W1-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[1]["work_log"] if e["id"] == "W1-1")
    result = svc.respond(chk, q, USER["role"], text=scripted["answer"]["text"])
    card = screen.card(result.items[0].id)
    screen.edit(card.item_id, {f.name: f.value for f in card.fields if f.value is not None})
    action = svc.con.execute("select action from review_events where item_id=?",
                             (card.item_id,)).fetchone()["action"]
    assert action == "approve"


def test_the_decision_is_a_choice_not_an_essay(svc):
    deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 3)
    planned = next(p for p in svc.plan_week_from_log(USER["user_id"],
                                                     entries_for_week(WEEKS[3]))
                   if p.entry_id == "W3-1")
    q = svc.ask_planned(chk, planned, USER["role"])
    scripted = next(e for e in WEEKS[3]["work_log"] if e["id"] == "W3-1")
    svc.respond(chk, q, USER["role"], option_key="new_way",
                comment=scripted["answer"]["text"])
    dq = svc.ask_planned(chk, svc.decision_question(q), USER["role"])
    assert dq.allow_free_text is False
    with pytest.raises(ValueError):
        svc.respond(chk, dq, USER["role"], text="I suppose we keep both?")


# ---------------------------------------------------------------- the report reads right

def test_the_report_separates_replacing_from_adding(svc):
    from app.report import build_report, render_markdown
    deploy_item(svc)
    svc.clock.day = date.fromisoformat(WEEKS[4]["date"])
    chk, result, _ = answer_new_way(svc, 4, "W4-1", "replace")
    svc.review(result.items[0].id, "approve")
    report = build_report(svc, chk)
    assert [line.topic_key for line in report.replaced] == [DEPLOY]
    assert report.added == []
    text = render_markdown(report)
    assert "Replaced what we had" in text


def test_a_one_off_is_reported_as_a_one_off(svc):
    from app.report import build_report, render_markdown
    deploy_item(svc)
    svc.clock.day = date.fromisoformat(WEEKS[3]["date"])
    chk, result, _ = answer_new_way(svc, 3, "W3-1", "exception")
    svc.review(result.items[0].id, "approve")
    report = build_report(svc, chk)
    assert [line.topic_key for line in report.one_offs] == [DEPLOY]
    assert "one-off" in render_markdown(report).lower()


def test_a_description_is_not_repeated_as_a_note(svc):
    from app.report import build_report
    deploy_item(svc)
    svc.clock.day = date.fromisoformat(WEEKS[4]["date"])
    chk, result, _ = answer_new_way(svc, 4, "W4-1", "replace")
    svc.review(result.items[0].id, "approve")
    report = build_report(svc, chk)
    assert report.notes == [], "it became an item; it is not a loose note"


# ---------------------------------------------------------------- the person's own input

def test_a_typed_log_becomes_entries():
    from app.worklog import entries_from_text
    typed = """
    - Deployed the search service to staging again.
    * Rotated the API keys.

    Paired on the new onboarding script.
    """
    entries = entries_from_text(typed)
    assert [e.text for e in entries] == [
        "Deployed the search service to staging again.",
        "Rotated the API keys.",
        "Paired on the new onboarding script.",
    ]
    assert len({e.id for e in entries}) == 3


def test_an_empty_log_asks_nothing():
    from app.worklog import entries_from_text
    assert entries_from_text("   \n\n- \n") == []


def test_a_typed_line_is_matched_like_any_other(svc):
    from app.worklog import entries_from_text
    deploy_item(svc)
    typed = entries_from_text("- deployed the billing service to staging")
    match = match_entry(typed[0], svc.confirmed_items())
    assert match.kind is EntryKind.repeat and match.topic_key == DEPLOY


def test_the_demo_hands_over_the_week_as_text():
    from app.demo import log_text_for
    text = log_text_for(PERSONA, 2)
    assert text.splitlines() == [f"- {e['text']}" for e in WEEKS[2]["work_log"]]


def test_james_answer_is_found_by_the_line_he_wrote():
    """The log can be typed, so the prefill cannot depend on our own entry ids."""
    from app.demo import log_answer_for
    from app.worklog import entries_from_text
    entries = entries_from_text(log_text_for_week(1))
    first = entries[0]
    assert first.id not in {e["id"] for e in WEEKS[1]["work_log"]}
    assert log_answer_for(PERSONA, 1, first.id, first.text).startswith("I ran the test suite")
    assert log_answer_for(PERSONA, 1, "nope", "something he never wrote") is None


def log_text_for_week(week_index: int) -> str:
    from app.demo import log_text_for
    return log_text_for(PERSONA, week_index)


def test_a_week_can_start_with_no_questions_asked():
    from app.demo import week_session
    svc, persona, chk = week_session(week_index=2, ask_log=False)
    assert svc.unanswered(chk.id) == []
    assert svc.confirmed_items(), "last week is still in the guide"


def test_the_service_asks_a_whole_log_at_once(svc):
    from app.worklog import entries_from_text
    chk = svc.start_checkin(USER["user_id"], 1)
    asked = svc.ask_week_from_log(chk, entries_from_text(log_text_for_week(1)),
                                  USER["role"])
    assert len(asked) == len(WEEKS[1]["work_log"])
    assert [q.id for q in svc.unanswered(chk.id)] == [q.id for q in asked]


def test_an_answered_question_can_be_read_back(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    planned = svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[1]))[0]
    q = svc.ask_planned(chk, planned, USER["role"])
    assert svc.answer_of(q.id) is None
    scripted = next(e for e in WEEKS[1]["work_log"] if e["id"] == "W1-1")
    svc.respond(chk, q, USER["role"], text=scripted["answer"]["text"])
    stored = svc.answer_of(q.id)
    assert stored is not None and stored.text.startswith("I ran the test suite")


def test_the_question_does_not_repeat_the_line_back(svc):
    """The screen shows his line once, as the heading; the question is the question."""
    chk = svc.start_checkin(USER["user_id"], 1)
    for planned in svc.plan_week_from_log(USER["user_id"], entries_for_week(WEEKS[1])):
        q = svc.ask_planned(chk, planned, USER["role"])
        assert planned.entry_text not in q.text
        assert "You wrote" not in q.text
        assert q.text.endswith("?")


def test_a_followup_sits_next_to_its_parent_in_the_whole_list(svc):
    """Navigation walks this list, so the decision must not land at the end."""
    deploy_item(svc)
    chk = svc.start_checkin(USER["user_id"], 3)
    asked = svc.ask_week_from_log(chk, entries_for_week(WEEKS[3]), USER["role"])
    scripted = next(e for e in WEEKS[3]["work_log"] if e["id"] == asked[0].entry_id)
    svc.respond(chk, asked[0], USER["role"], option_key="new_way",
                comment=scripted["answer"]["text"])
    decision = svc.ask_planned(chk, svc.decision_question(asked[0]), USER["role"])
    assert [q.id for q in svc.questions_of(chk.id)] == [
        asked[0].id, decision.id, asked[1].id]
