"""The weekly report: what the person gets back for answering.

Writing this up by hand is one of the jobs people dislike, so plain code builds it from
stored rows - the questions asked, what the person decided, what the guide learned and
what is still open. No LLM, and no number that is not counted here (rule 8).
"""
from __future__ import annotations

from typing import Optional

from .metrics import coverage, one_click_answers, review_quality
from .models import (
    AnswerOutcome, Checkin, Gap, GapReason, Item, ItemStatus, OpenItem, ReportLine,
    WeeklyReport,
)
from .service import CheckinService

FIELD_LABELS = {
    "who_grants": "who grants it", "how_to_request": "how to request it",
    "typical_wait": "typical wait", "renewal_note": "renewal", "renewal_date": "renewal date",
    "credential_pointer": "credential lives in", "url": "link", "purpose": "what it is for",
    "when_to_use": "when to use it", "known_catch": "known catch",
    "how_to_reach": "how to reach them", "best_time": "timing", "topic": "helps with",
}
NAME_FIELDS = ("system", "name", "name_or_role")
MAX_SUMMARY = 200


OPEN_REASONS = {
    GapReason.missing: "nothing recorded yet",
    GapReason.new: "you mentioned it, nothing recorded yet",
    GapReason.stale: "due for a re-check",
}


def plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _readable(value) -> str:
    """A list of steps reads as a sentence, not as a Python list."""
    if isinstance(value, list):
        return " then ".join(str(v) for v in value)
    return str(value)


def summarise(item: Item) -> str:
    """One line a person can read without opening the item."""
    data = item.payload.model_dump(mode="json", exclude_none=True)
    parts = [f"{FIELD_LABELS.get(k, k.replace('_', ' '))}: {_readable(v)}"
             for k, v in data.items() if k != "type" and k not in NAME_FIELDS]
    line = "; ".join(parts)
    return line[:MAX_SUMMARY - 1] + "…" if len(line) > MAX_SUMMARY else line


def open_item(gap: Gap, label: str) -> OpenItem:
    """Why this is still open, in the person's terms."""
    if gap.reason is GapReason.vague:
        fields = ", ".join(FIELD_LABELS.get(f, f.replace("_", " "))
                           for f in gap.missing_fields)
        detail = f"we have it, but {fields} is still blank"
    else:
        detail = OPEN_REASONS[gap.reason]
    return OpenItem(topic_key=gap.topic_key, label=label, reason=gap.reason, detail=detail)


def build_report(svc: CheckinService, checkin: Checkin) -> WeeklyReport:
    """Everything in the report is read back from the database, never remembered."""
    con = svc.con
    user = con.execute("select name from users where id = ?", (checkin.owner_id,)).fetchone()
    questions = svc.questions_of(checkin.id)
    answers = con.execute(
        "select id, question_id, text, option_key from answers where checkin_id = ?"
        " order by rowid", (checkin.id,)).fetchall()
    labels = {c.topic_key: c.label for c in svc.checklist}

    def label_of(topic_key: str) -> str:
        return labels.get(topic_key,
                          topic_key.split(".", 1)[-1].replace("_", " ").capitalize())

    def line(item: Item, change: str) -> ReportLine:
        return ReportLine(topic_key=item.topic_key, label=label_of(item.topic_key),
                          change=change, summary=summarise(item), item_id=item.id)

    answer_ids = {row["id"] for row in answers}
    week_items = [i for i in svc.items_for(checkin.owner_id)
                  if i.source_answer_id in answer_ids]
    edited_ids = {r["item_id"] for r in con.execute(
        "select distinct item_id from review_events where action = 'edit'")}

    confirmed_now = [i for i in week_items if i.status is ItemStatus.confirmed]
    replaced = [line(i, "replaced") for i in confirmed_now if i.replaces]
    one_offs = [line(i, "one_off") for i in confirmed_now if i.exception_to]
    added = [line(i, "added") for i in confirmed_now
             if not i.replaces and not i.exception_to]
    edited = [line(i, "edited") for i in week_items
              if i.status is ItemStatus.confirmed and i.id in edited_ids]
    dropped = [line(i, "dropped") for i in week_items if i.status is ItemStatus.rejected]
    waiting = sum(1 for i in week_items if i.status is ItemStatus.draft)

    reconfirmed: list[ReportLine] = []
    notes: list[str] = []
    for row in answers:
        if not row["option_key"]:
            continue
        question = svc.get_question(row["question_id"])
        option = next((o for o in question.options if o.key == row["option_key"]), None)
        if option is None:
            continue
        # A comment that became an item is already in the guide; only loose notes here.
        if row["text"] != option.label and option.outcome in (
                AnswerOutcome.reconfirm, AnswerOutcome.skip):
            notes.append(row["text"])
        if option.outcome is AnswerOutcome.reconfirm:
            reconfirmed += [line(i, "reconfirmed") for i in svc.items_for(checkin.owner_id)
                            if i.topic_key == question.target_topic_key
                            and i.status in (ItemStatus.confirmed, ItemStatus.stale)]

    quality = review_quality(con, checkin.id)
    flagged_labels = [label_of(i.topic_key) for i in week_items if i.unsupported_at_draft]
    week_of = checkin.started_at.date()

    return WeeklyReport(
        owner_id=checkin.owner_id, owner_name=user["name"] if user else checkin.owner_id,
        week_index=checkin.week_index, week_of=week_of,
        questions_asked=len(questions), questions_answered=len(answers),
        answered_in_one_click=one_click_answers(con, checkin.id),
        followups=sum(1 for q in questions if q.is_followup),
        added=added, edited=edited, dropped=dropped, reconfirmed=reconfirmed,
        replaced=replaced, one_offs=one_offs,
        waiting_to_confirm=waiting, notes=notes,
        still_open=[open_item(g, label_of(g.topic_key))
                    for g in svc.find_gaps(checkin.owner_id, week_of)],
        coverage=coverage(svc.confirmed_items(checkin.owner_id), svc.checklist),
        review=quality, flagged_labels=flagged_labels,
    )


def _bullets(lines: list[ReportLine]) -> list[str]:
    return [f"- **{line.label}** - {line.summary}" if line.summary
            else f"- **{line.label}**" for line in lines]


def render_markdown(report: WeeklyReport) -> str:
    """The report as the person reads it. Every number here was counted, not estimated."""
    out = [f"# Weekly check-in - {report.owner_name}, Week {report.week_index}"
           f" ({report.week_of.isoformat()})", ""]

    if report.questions_asked:
        said = (f"You answered {report.questions_answered} of"
                f" {plural(report.questions_asked, 'question')} this week")
        if report.answered_in_one_click:
            said += f", {report.answered_in_one_click} of them in one click"
        out += [said + ".", ""]
    else:
        out += ["No questions were asked this week.", ""]

    out += ["## Added to the guide"]
    out += _bullets(report.added) if report.added else [
        "Nothing was added to the guide this week."]
    out += [""]

    if report.replaced:
        out += ["## Replaced what we had", *_bullets(report.replaced),
                "That is how it works from now on.", ""]
    if report.one_offs:
        out += ["## Kept as a one-off", *_bullets(report.one_offs),
                "The recorded way is unchanged.", ""]
    if report.edited:
        out += ["## You corrected", *_bullets(report.edited), ""]
    if report.dropped:
        out += ["## You dropped", *_bullets(report.dropped), ""]
    if report.reconfirmed:
        out += ["## Still true, re-confirmed", *_bullets(report.reconfirmed), ""]
    if report.notes:
        out += ["## Your notes", *[f"- {note}" for note in report.notes], ""]
    if report.waiting_to_confirm:
        out += [f"{plural(report.waiting_to_confirm, 'draft')} still waiting for you.", ""]

    out += ["## Still open"]
    out += [f"- **{item.label}** - {item.detail}" for item in report.still_open] or [
        "Nothing is open: the checklist is covered."]
    out += [""]

    out += ["## This week in numbers",
            f"- The guide covers {report.coverage.covered} of"
            f" {report.coverage.total} topics on your checklist"]
    if report.review.reviewed:
        out += [f"- You reviewed {plural(report.review.reviewed, 'draft')} and"
                f" changed {report.review.changed} of them"]
    if report.review.flagged:
        out += [f"- On {plural(report.review.flagged, 'draft')}"
                f" ({', '.join(report.flagged_labels)}) the AI went beyond what you said;"
                f" you changed {report.review.flagged_changed} of those"]
    return "\n".join(out).rstrip() + "\n"


def weekly_report_markdown(svc: CheckinService, checkin: Checkin) -> str:
    return render_markdown(build_report(svc, checkin))
