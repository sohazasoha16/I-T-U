"""Run James's week from fixtures: `python -m app.demo`

Two ways in:
- `run_week(...)` plays a scripted week end to end (the terminal demo).
- `week_session(n)` plays weeks 1..n-1, then asks week n's questions and stops, leaving
  them for a person to answer. That is what the Streamlit screen uses.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from .db import add_user, connect
from .gaps import load_checklist
from .llm import FixtureLLM
from .metrics import coverage, facts_recovered, one_click_answers
from .models import Checkin, Gap, GapReason, PlannedQuestion, Question, WorkLogEntry
from .questions import qtype_for
from .worklog import entries_for_week
from .redaction import pointer_hint, scan
from .report import weekly_report_markdown
from .service import CheckinService

ROOT = Path(__file__).resolve().parent.parent
PERSONA_PATH = ROOT / "data" / "persona_james.json"


def load_persona() -> dict:
    return json.loads(PERSONA_PATH.read_text())


def week_of(persona: dict, week_index: int) -> dict:
    return next(w for w in persona["weeks"] if w["week_index"] == week_index)


def log_text_for(persona: dict, week_index: int) -> str:
    """The week's log as the person would have typed it, one bullet per line."""
    lines = [f"- {entry['text']}"
             for entry in week_of(persona, week_index).get("work_log", [])]
    return "\n".join(lines)


def _same_line(left: str, right: str) -> bool:
    return " ".join(left.lower().split()) == " ".join(right.lower().split())


def log_answer_for(persona: dict, week_index: int, entry_id: Optional[str] = None,
                   entry_text: Optional[str] = None) -> Optional[str]:
    """James's scripted answer for one line of his log.

    The log can be typed in, so a line is found by what it says, not only by the id
    our own parser gave it.
    """
    for entry in week_of(persona, week_index).get("work_log", []):
        if entry["id"] == entry_id or (entry_text and _same_line(entry["text"],
                                                                 entry_text)):
            return entry.get("answer", {}).get("text")
    return None


def scripted_log_answer(persona: dict, week_index: int, entry_id: str) -> dict:
    for entry in week_of(persona, week_index).get("work_log", []):
        if entry["id"] == entry_id:
            return entry.get("answer", {})
    return {}


def play_log_week(svc: CheckinService, persona: dict, week: dict, verbose: bool = True,
                  auto_approve: bool = True) -> Checkin:
    """A whole week driven by James's own log, answered the way the persona scripts it."""
    user = persona["persona"]
    chk = svc.start_checkin(user["user_id"], week["week_index"])
    for planned in svc.plan_week_from_log(user["user_id"], entries_for_week(week)):
        answer = scripted_log_answer(persona, week["week_index"], planned.entry_id)
        q = svc.ask_planned(chk, planned, user["role"])
        if verbose:
            print(f"\n- {planned.entry_text}")
            print(f"  Q: {q.text}")
        if answer.get("option") and not answer.get("text"):
            result = svc.respond(chk, q, user["role"], option_key=answer["option"])
        elif answer.get("option"):
            result = svc.respond(chk, q, user["role"], option_key=answer["option"],
                                 comment=answer["text"])
        else:
            result = svc.respond(chk, q, user["role"], text=answer.get("text", ""))
        if verbose and result.reconfirmed:
            print(f"  A: {answer.get('option')} - re-confirmed, nothing retyped")
        elif verbose:
            print(f"  A: {(answer.get('text') or '')[:70]}...")
        if answer.get("decision"):
            follow = svc.decision_question(q)
            dq = svc.ask_planned(chk, follow, user["role"])
            svc.respond(chk, dq, user["role"], option_key=answer["decision"])
            if verbose:
                print(f"  Q: {dq.text}")
                print(f"  A: {answer['decision']}")
        for item in result.items:
            if auto_approve:
                svc.review(item.id, "approve")
            if verbose:
                state = "confirmed" if auto_approve else "draft, waiting for James"
                print(f"  {state} {item.topic_key}:"
                      f" {item.payload.model_dump(exclude_none=True)}")
    svc.finish_checkin(chk)
    return chk


def demo_answer_for(persona: dict, week_index: int, topic_key: str) -> Optional[str]:
    """James's scripted answer for one topic, so the offline demo has words to work with."""
    for scripted in week_of(persona, week_index)["scripted_answers"]:
        if scripted["gap"] == topic_key:
            return scripted["text"]
    return None


class WeekClock:
    """A clock the demo moves from week to week, so staleness is real."""

    def __init__(self, when: datetime):
        self.when = when

    def __call__(self) -> datetime:
        return self.when

    def set_week(self, week: dict) -> None:
        self.when = datetime.fromisoformat(week["date"] + "T09:00:00")


def plan_question_for(svc: CheckinService, owner_id: str, topic_key: str) -> PlannedQuestion:
    """Ask about a topic with the reason the gap finder gives it today.

    A topic we already know something about becomes a repeat question, which is what
    gives it the "same as usual" options instead of a blank box.
    """
    gap = next((g for g in svc.find_gaps(owner_id) if g.topic_key == topic_key), None)
    if gap is None:
        entry = svc._entry(topic_key)
        gap = Gap(topic_key=topic_key, reason=GapReason.missing,
                  priority=entry.priority if entry else 3)
    return PlannedQuestion(gap=gap, qtype=qtype_for(gap))


def ask_week_questions(svc: CheckinService, persona: dict, week: dict,
                       checkin: Checkin) -> list[Question]:
    """Ask this week's questions and stop. Nobody has answered them yet."""
    user = persona["persona"]
    asked = []
    for scripted in week["scripted_answers"]:
        planned = plan_question_for(svc, user["user_id"], scripted["gap"])
        asked.append(svc.ask_planned(checkin, planned, user["role"]))
    return asked


def run_week(svc: CheckinService, persona: dict, week: dict, verbose: bool = True,
             auto_approve: bool = True):
    """Ask the week's questions and store the answers and drafts.

    auto_approve is for the scripted demo only. A real week leaves every draft for the
    person to confirm, which is what the confirm screen is for.
    """
    user = persona["persona"]
    chk = svc.start_checkin(user["user_id"], week["week_index"])
    for scripted in week["scripted_answers"]:
        planned = plan_question_for(svc, user["user_id"], scripted["gap"])
        q = svc.ask_planned(chk, planned, user["role"])
        a, items = svc.answer(chk, q, scripted["text"], user["role"])
        if verbose:
            print(f"Q: {q.text}\nA: {a.text[:70]}...")
            if a.redacted:
                print("   ! " + str(pointer_hint(scan(scripted["text"]))))
        for it in items:
            if auto_approve:
                svc.review(it.id, "approve")
            if verbose:
                state = "confirmed" if auto_approve else "draft, waiting for James"
                flag = " (went beyond the answer)" if it.unsupported_at_draft else ""
                print(f"   {state} {it.topic_key}{flag}:"
                      f" {it.payload.model_dump(exclude_none=True)}")
    svc.finish_checkin(chk)


def build_service(persona: dict, week: dict, db_path: str = ":memory:",
                  clock: Optional[WeekClock] = None) -> CheckinService:
    """A service with James loaded and the clock set to that week."""
    con = connect(db_path)
    u = persona["persona"]
    add_user(con, u["user_id"], u["name"], u["role"], persona["department"])
    clock = clock or WeekClock(datetime.fromisoformat(week["date"] + "T09:00:00"))
    return CheckinService(con, FixtureLLM(), clock, checklist=load_checklist(persona))


def week_session(week_index: int = 1, db_path: str = ":memory:", ask_log: bool = True
                 ) -> tuple[CheckinService, dict, Checkin]:
    """Earlier weeks played and confirmed, then this week started.

    ask_log=False stops before the questions, for the screen where the person hands in
    their own log first.
    """
    persona = load_persona()
    current = week_of(persona, week_index)
    clock = WeekClock(datetime.fromisoformat(current["date"] + "T09:00:00"))
    svc = build_service(persona, current, db_path, clock=clock)
    for week in persona["weeks"]:
        if week["week_index"] >= week_index:
            break
        clock.set_week(week)
        play_log_week(svc, persona, week, verbose=False, auto_approve=True)
    clock.set_week(current)
    checkin = svc.start_checkin(persona["persona"]["user_id"], week_index)
    if ask_log:
        svc.ask_week_from_log(checkin, entries_for_week(current),
                              persona["persona"]["role"])
    return svc, persona, checkin


def seeded_service(week_index: int = 1, db_path: str = ":memory:",
                   auto_approve: bool = False) -> tuple[CheckinService, dict]:
    """One week asked and answered, drafts left unreviewed."""
    persona = load_persona()
    week = week_of(persona, week_index)
    svc = build_service(persona, week, db_path)
    run_week(svc, persona, week, verbose=False, auto_approve=auto_approve)
    return svc, persona


def last_checkin(svc: CheckinService, week_index: int) -> Checkin:
    row = svc.con.execute(
        "select * from checkins where week_index = ? order by rowid desc limit 1",
        (week_index,)).fetchone()
    return Checkin(id=row["id"], owner_id=row["owner_id"], week_index=row["week_index"],
                   started_at=datetime.fromisoformat(row["started_at"]),
                   n_questions=row["n_questions"])


def main(persona: Optional[dict] = None) -> None:
    """All four of James's weeks, driven by his own log, from fixtures."""
    persona = persona or load_persona()
    first = persona["weeks"][0]
    clock = WeekClock(datetime.fromisoformat(first["date"] + "T09:00:00"))
    svc = build_service(persona, first, clock=clock)
    checkin = None
    for week in persona["weeks"]:
        clock.set_week(week)
        print(f"\n==== Week {week['week_index']} ({week['date']}) ====")
        checkin = play_log_week(svc, persona, week)

    print()
    print(weekly_report_markdown(svc, checkin))
    covered = coverage(svc.confirmed_items(), svc.checklist)
    clicks = sum(one_click_answers(svc.con, r["id"])
                 for r in svc.con.execute("select id from checkins"))
    got = facts_recovered(svc.confirmed_items(), persona["planted_facts"])
    print(f"After four weeks: {covered.covered} of {covered.total} checklist topics,"
          f" {clicks} answers given in one click.")
    print(f"Planted facts the log covers: {sorted(got)}"
          f" (the other facts are only in the older scripted_answers set).")


if __name__ == "__main__":
    main()
