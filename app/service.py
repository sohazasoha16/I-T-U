"""The check-in workflow: ask, answer, draft, review, save.

Plain code decides what happens and what is allowed. The LLM only phrases
questions and extracts drafts. Only confirmed items count as knowledge.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from typing import Annotated, Callable, Iterable, Optional, Sequence

from pydantic import Field, TypeAdapter

from .db import new_id
from .gaps import find_gaps as find_gaps_in
from .llm import LLM
from .models import (
    Answer, AnswerOption, AnswerOutcome, Checkin, ChecklistEntry, EntryMatch, Gap, GapReason,
    Item, ItemStatus, ItemType, Payload, PlannedQuestion, Question, QuestionRequest,
    QuestionType, Response, ReviewEvent, Visibility, WorkLogEntry, ExtractionRequest,
)
from .questions import (
    CHANGED_SOMETHING, decision_for, options_for, pick_questions, plan_from_matches,
)
from .worklog import match_entries, name_of
from .redaction import scan
from .support import unsupported_fields

PayloadAdapter = TypeAdapter(Annotated[Payload, Field(discriminator="type")])
Clock = Callable[[], datetime]


class CheckinService:
    def __init__(self, con: sqlite3.Connection, llm: LLM, clock: Clock = datetime.now,
                 checklist: Optional[Sequence[ChecklistEntry]] = None):
        self.con = con
        self.llm = llm
        self.clock = clock
        self.checklist: list[ChecklistEntry] = list(checklist or [])

    def _entry(self, topic_key: str) -> Optional[ChecklistEntry]:
        return next((e for e in self.checklist if e.topic_key == topic_key), None)

    # ---------- audit ----------

    def _audit(self, actor: str, action: str, target_type: str, target_id: str,
               detail: str | None = None) -> None:
        self.con.execute(
            "insert into audit_log(id, at, actor_id, action, target_type, target_id, detail)"
            " values (?,?,?,?,?,?,?)",
            (new_id("aud"), self.clock().isoformat(), actor, action, target_type, target_id, detail),
        )

    # ---------- check-in ----------

    def start_checkin(self, user_id: str, week_index: int) -> Checkin:
        c = Checkin(id=new_id("chk"), owner_id=user_id, week_index=week_index,
                    started_at=self.clock())
        self.con.execute(
            "insert into checkins(id, owner_id, week_index, started_at) values (?,?,?,?)",
            (c.id, c.owner_id, c.week_index, c.started_at.isoformat()),
        )
        self._audit(user_id, "start_checkin", "checkin", c.id)
        self.con.commit()
        return c

    def ask(self, checkin: Checkin, topic_key: str, role: str,
            reason: GapReason = GapReason.missing, qtype: QuestionType = QuestionType.who_where
            ) -> Question:
        """Ask about one topic directly. The planner path is ask_planned()."""
        planned = PlannedQuestion(
            gap=Gap(topic_key=topic_key, reason=reason,
                    priority=(e.priority if (e := self._entry(topic_key)) else 3)),
            qtype=qtype)
        return self.ask_planned(checkin, planned, role)

    def ask_planned(self, checkin: Checkin, planned: PlannedQuestion, role: str,
                    recent_context: Iterable[str] = ()) -> Question:
        """Phrase and store a question the picker chose. Code owns the gap and the type."""
        req = self.question_request(planned, role, checkin.week_index, recent_context)
        text = self.llm.phrase_question(req).text
        q = Question(id=new_id("q"), checkin_id=checkin.id, qtype=planned.qtype, text=text,
                     target_topic_key=planned.gap.topic_key, gap_reason=planned.gap.reason,
                     is_followup=planned.is_followup,
                     parent_question_id=planned.parent_question_id,
                     entry_id=planned.entry_id,
                     allow_free_text=planned.allow_free_text,
                     # an empty list means "no menu", which is not the same as unset
                     options=(planned.options if planned.options is not None
                              else options_for(planned)))
        self.con.execute(
            "insert into questions(id, checkin_id, qtype, text, target_topic_key, gap_reason,"
            " is_followup, parent_question_id, options_json, allow_free_text, entry_id)"
            " values (?,?,?,?,?,?,?,?,?,?,?)",
            (q.id, q.checkin_id, q.qtype.value, q.text, q.target_topic_key, q.gap_reason.value,
             int(q.is_followup), q.parent_question_id,
             json.dumps([o.model_dump(mode="json") for o in q.options]),
             int(q.allow_free_text), q.entry_id),
        )
        self.con.execute("update checkins set n_questions = n_questions + 1 where id = ?",
                         (checkin.id,))
        self.con.commit()
        return q

    # ---------- gaps and plan (plain code) ----------

    def items_for(self, owner_id: str) -> list[Item]:
        return [_row_to_item(r) for r in self.con.execute(
            "select * from items where owner_id = ? order by created_at", (owner_id,))]

    def find_gaps(self, owner_id: str, today: Optional[date] = None,
                  mentioned_topic_keys: Iterable[str] = ()) -> list[Gap]:
        return find_gaps_in(self.items_for(owner_id), self.checklist,
                            today or self.clock().date(), mentioned_topic_keys)

    def question_request(self, planned: PlannedQuestion, role: str, week_index: int,
                         recent_context: Iterable[str] = ()) -> QuestionRequest:
        return QuestionRequest(role=role, week_index=week_index, gap=planned.gap,
                               qtype=planned.qtype, entry_text=planned.entry_text,
                               subject=planned.gap.note, recent_context=list(recent_context))

    def match_log(self, owner_id: str, entries: Iterable[WorkLogEntry]) -> list[EntryMatch]:
        """What plain code makes of each line: already known, or new."""
        return match_entries(entries, self.confirmed_items(owner_id))

    def plan_week_from_log(self, owner_id: str,
                           entries: Iterable[WorkLogEntry]) -> list[PlannedQuestion]:
        """This week's questions, every one of them about a line the person wrote."""
        return plan_from_matches(self.match_log(owner_id, entries))

    def decision_question(self, question: Question) -> Optional[PlannedQuestion]:
        """Ask whether a change sticks - but only when the person said it changed."""
        row = self.con.execute(
            "select option_key from answers where question_id = ? order by rowid desc limit 1",
            (question.id,)).fetchone()
        if row is None or row["option_key"] not in CHANGED_SOMETHING:
            return None
        known = self._live_item(question.target_topic_key)
        subject = None
        if known:
            entry = self._entry(known.topic_key)
            subject = entry.label if entry else name_of(known)
        return decision_for(question, subject=subject)

    def _live_item(self, topic_key: Optional[str]) -> Optional[Item]:
        """The procedure we currently keep for a topic: confirmed, not a one-off."""
        if not topic_key:
            return None
        rows = self.con.execute(
            "select * from items where topic_key = ? and status = 'confirmed'"
            " and exception_to is null order by rowid", (topic_key,)).fetchall()
        return _row_to_item(rows[-1]) if rows else None

    def exceptions_for(self, item_id: str) -> list[Item]:
        """One-off variations the person chose to keep next to a procedure."""
        return [_row_to_item(r) for r in self.con.execute(
            "select * from items where exception_to = ? and status = 'confirmed'"
            " order by rowid", (item_id,))]

    def plan_week(self, owner_id: str, week_index: int, today: Optional[date] = None,
                  mentioned_topic_keys: Iterable[str] = ()) -> list[PlannedQuestion]:
        """This week's questions, decided from stored items and the role checklist."""
        gaps = self.find_gaps(owner_id, today, mentioned_topic_keys)
        return pick_questions(gaps, week_index)

    def get_question(self, question_id: str) -> Question:
        row = self.con.execute("select * from questions where id = ?",
                               (question_id,)).fetchone()
        if row is None:
            raise KeyError(question_id)
        return _row_to_question(row)

    def questions_of(self, checkin_id: str) -> list[Question]:
        """Every question of a check-in, in the order they are put to the person:
        a follow-up sits right after the question it came from."""
        return [_row_to_question(r) for r in self.con.execute(
            "select q.* from questions q"
            " left join questions p on p.id = q.parent_question_id"
            " where q.checkin_id = ?"
            " order by coalesce(p.rowid, q.rowid), q.is_followup, q.rowid",
            (checkin_id,))]

    def unanswered(self, checkin_id: str) -> list[Question]:
        """The questions still waiting for the person, in the order they were asked."""
        return [_row_to_question(r) for r in self.con.execute(
            "select q.* from questions q"
            " left join questions p on p.id = q.parent_question_id"
            " where q.checkin_id = ? and not exists"
            " (select 1 from answers a where a.question_id = q.id)"
            " order by coalesce(p.rowid, q.rowid), q.is_followup, q.rowid",
            (checkin_id,))]

    def answer_of(self, question_id: str) -> Optional[Answer]:
        """What the person said to one question, if they have answered it yet."""
        row = self.con.execute(
            "select * from answers where question_id = ? order by rowid desc limit 1",
            (question_id,)).fetchone()
        if row is None:
            return None
        return Answer(id=row["id"], checkin_id=row["checkin_id"],
                      question_id=row["question_id"], text=row["text"],
                      option_key=row["option_key"], redacted=bool(row["redacted"]),
                      substance_score=row["substance_score"])

    def ask_week_from_log(self, checkin: Checkin, entries: Iterable[WorkLogEntry],
                          role: str) -> list[Question]:
        """Ask about every line of the log the person just handed in."""
        return [self.ask_planned(checkin, planned, role)
                for planned in self.plan_week_from_log(checkin.owner_id, entries)]

    def _insert_answer(self, a: Answer) -> None:
        self.con.execute(
            "insert into answers(id, checkin_id, question_id, text, option_key, redacted,"
            " substance_score) values (?,?,?,?,?,?,?)",
            (a.id, a.checkin_id, a.question_id, a.text, a.option_key, int(a.redacted),
             a.substance_score),
        )

    # ---------- answering ----------

    def respond(self, checkin: Checkin, question: Question, role: str,
                option_key: Optional[str] = None, comment: Optional[str] = None,
                text: Optional[str] = None) -> Response:
        """One answer to one question, however the person gave it.

        They either picked an option or typed something. Picking "same as usual" is the
        whole point: it re-confirms what is already known without typing and without an
        LLM call. A comment on a reconfirm or a skip is kept as a note - it is not mined
        for new items, because nothing was claimed to have changed.
        """
        words = (comment or text or "").strip()
        if option_key is None:
            if not question.allow_free_text:
                raise ValueError("this question is a choice: pick one of the options")
            if not words:
                raise ValueError("an answer needs some words, or one of the options")
            a, items = self.answer(checkin, question, words, role)
            return Response(answer=a, outcome=AnswerOutcome.detail, items=items)

        option = next((o for o in question.options if o.key == option_key), None)
        if option is None:
            raise ValueError(f"{option_key!r} is not one of the options for this question")

        if option.outcome is AnswerOutcome.detail:
            if not words:
                raise ValueError(f"{option.key!r} needs a comment: {option.comment_prompt}")
            a, items = self.answer(checkin, question, words, role, option_key=option.key)
            self._audit(checkin.owner_id, "answer_option", "question", question.id, option.key)
            self.con.commit()
            return Response(answer=a, option_key=option.key, outcome=option.outcome, items=items)

        if option.outcome in (AnswerOutcome.replace, AnswerOutcome.exception):
            return self._decide(checkin, question, option, words)

        targets: list[Item] = []
        if option.outcome is AnswerOutcome.reconfirm:
            targets = [i for i in self.items_for(checkin.owner_id)
                       if i.topic_key == question.target_topic_key
                       and i.status in (ItemStatus.confirmed, ItemStatus.stale)]
            if not targets:
                raise ValueError(
                    f"nothing is recorded for {question.target_topic_key} yet,"
                    " so there is nothing to re-confirm")

        a = self._store_note(checkin, question, option, words)
        reconfirmed = [self.reconfirm(i.id) for i in targets]
        self._audit(checkin.owner_id, "answer_option", "question", question.id, option.key)
        self.con.commit()
        return Response(answer=a, option_key=option.key, outcome=option.outcome,
                        reconfirmed=reconfirmed)

    def _decide(self, checkin: Checkin, question: Question, option: AnswerOption,
                words: str) -> Response:
        """Replace what we keep, or keep it and note a one-off.

        Both act on the drafts the person's own description just produced, and neither
        changes anything until those drafts are confirmed (rule 2).
        """
        target = self._live_item(question.target_topic_key)
        if target is None:
            raise ValueError(f"nothing is recorded for {question.target_topic_key},"
                             " so there is nothing to replace or make an exception to")
        drafts = self._drafts_of(question.parent_question_id)
        if not drafts:
            raise ValueError("there is no description to act on yet")
        column = "replaces" if option.outcome is AnswerOutcome.replace else "exception_to"
        for draft in drafts:
            self.con.execute(f"update items set {column} = ? where id = ?",
                             (target.id, draft.id))
            self._audit(checkin.owner_id, f"mark_{option.outcome.value}", "item", draft.id,
                        target.id)
        a = self._store_note(checkin, question, option, words)
        self._audit(checkin.owner_id, "answer_option", "question", question.id, option.key)
        self.con.commit()
        return Response(answer=a, option_key=option.key, outcome=option.outcome,
                        items=[self.get_item(d.id) for d in drafts])

    def _drafts_of(self, question_id: Optional[str]) -> list[Item]:
        """The drafts that came out of one question's answer."""
        if not question_id:
            return []
        return [_row_to_item(r) for r in self.con.execute(
            "select i.* from items i join answers a on a.id = i.source_answer_id"
            " where a.question_id = ? and i.status = 'draft' order by i.rowid",
            (question_id,))]

    def _store_note(self, checkin: Checkin, question: Question, option: AnswerOption,
                    words: str) -> Answer:
        """Store an answer that needs no model: the option they picked, plus any note."""
        scanned = scan(words or option.label)
        a = Answer(id=new_id("ans"), checkin_id=checkin.id, question_id=question.id,
                   text=scanned.redacted_text, option_key=option.key,
                   redacted=bool(scanned.findings), substance_score=0)
        self._insert_answer(a)
        if scanned.findings:
            kinds = ",".join(sorted({f.kind for f in scanned.findings}))
            self._audit(checkin.owner_id, "redact_secret", "answer", a.id, kinds)
        return a

    def reconfirm(self, item_id: str) -> Item:
        """The person says this is still right. Stamp it; do not duplicate it.

        It is written as an 'approve' review event because that is what it is: a person
        looking at an item and standing behind it.
        """
        item = self.get_item(item_id)
        if item.status not in (ItemStatus.confirmed, ItemStatus.stale):
            raise ValueError(f"item {item_id} is {item.status.value}, not confirmed")
        item.status = ItemStatus.confirmed
        item.last_confirmed = self.clock().date()
        self.con.execute("update items set status=?, last_confirmed=? where id=?",
                         (item.status.value, item.last_confirmed.isoformat(), item.id))
        ev = ReviewEvent(id=new_id("rev"), item_id=item.id, action="approve",
                         changed_fields=[], at=self.clock())
        self.con.execute(
            "insert into review_events(id, item_id, action, changed_fields, seconds_on_item,"
            " was_flagged, at) values (?,?,?,?,?,?,?)",
            (ev.id, ev.item_id, ev.action, json.dumps([]), None, 0, ev.at.isoformat()),
        )
        self._audit(item.owner_id, "reconfirm", "item", item.id, item.topic_key)
        self.con.commit()
        return item

    def answer(self, checkin: Checkin, question: Question, text: str, role: str,
               option_key: Optional[str] = None) -> tuple[Answer, list[Item]]:
        """Redact secrets, store the answer, extract draft items, store them as drafts.

        Redaction happens before the text reaches the LLM or the database (rule 3).
        """
        scanned = scan(text)
        safe_text = scanned.redacted_text
        resp = self.llm.extract(ExtractionRequest(
            role=role, question_text=question.text, answer_text=safe_text))
        a = Answer(id=new_id("ans"), checkin_id=checkin.id, question_id=question.id,
                   text=safe_text, option_key=option_key, redacted=bool(scanned.findings),
                   substance_score=resp.substance_score)
        self._insert_answer(a)
        if scanned.findings:
            kinds = ",".join(sorted({f.kind for f in scanned.findings}))
            self._audit(checkin.owner_id, "redact_secret", "answer", a.id, kinds)
        items = []
        for d in resp.items:
            entry = self._entry(d.topic_key)
            item = Item(
                id=new_id("itm"), owner_id=checkin.owner_id,
                item_type=ItemType(d.payload.type), topic_key=d.topic_key,
                payload=d.payload, status=ItemStatus.draft, visibility=Visibility.private,
                source_answer_id=a.id, source_quote=d.source_quote, created_at=self.clock(),
                # Judged once, here: did the model write anything the person did not say?
                unsupported_at_draft=bool(unsupported_fields(d.payload, safe_text)),
                **({"review_after_days": entry.review_after_days} if entry else {}),
            )
            self.con.execute(
                "insert into items(id, department, owner_id, item_type, topic_key, payload_json,"
                " status, visibility, source_answer_id, source_quote, unsupported_at_draft,"
                " created_at, review_after_days, replaces, exception_to)"
                " values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item.id, item.department, item.owner_id, item.item_type.value, item.topic_key,
                 item.payload.model_dump_json(), item.status.value, item.visibility.value,
                 item.source_answer_id, item.source_quote, int(item.unsupported_at_draft),
                 item.created_at.isoformat(), item.review_after_days, item.replaces,
                 item.exception_to),
            )
            self._audit(checkin.owner_id, "draft_item", "item", item.id, item.topic_key)
            items.append(item)
        self.con.commit()
        return a, items

    def finish_checkin(self, checkin: Checkin) -> None:
        self.con.execute("update checkins set finished_at = ? where id = ?",
                         (self.clock().isoformat(), checkin.id))
        self._audit(checkin.owner_id, "finish_checkin", "checkin", checkin.id)
        self.con.commit()

    # ---------- review ----------

    def get_item(self, item_id: str) -> Item:
        row = self.con.execute("select * from items where id = ?", (item_id,)).fetchone()
        if row is None:
            raise KeyError(item_id)
        return _row_to_item(row)

    def review(self, item_id: str, action: str, edits: Optional[dict] = None,
               seconds_on_item: Optional[float] = None) -> Item:
        """approve, edit or reject a draft. Only drafts can be reviewed."""
        item = self.get_item(item_id)
        if item.status != ItemStatus.draft:
            raise ValueError(f"item {item_id} is {item.status.value}, not a draft")
        changed: list[str] = []
        if action == "reject":
            item.status = ItemStatus.rejected
        elif action in ("approve", "edit"):
            if action == "edit":
                if not edits:
                    raise ValueError("edit needs at least one field")
                data = item.payload.model_dump(mode="json")
                unknown = [k for k in edits if k not in data or k == "type"]
                if unknown:
                    raise ValueError(f"cannot edit unknown fields: {unknown}")
                changed = [k for k, v in edits.items() if data.get(k) != v]
                data.update(edits)
                item.payload = PayloadAdapter.validate_python(data)
            item.status = ItemStatus.confirmed
            item.last_confirmed = self.clock().date()
        else:
            raise ValueError(f"unknown action {action!r}")

        if item.status is ItemStatus.confirmed and item.replaces:
            self._supersede(item.replaces, item.id)

        self.con.execute(
            "update items set status=?, payload_json=?, last_confirmed=? where id=?",
            (item.status.value, item.payload.model_dump_json(),
             item.last_confirmed.isoformat() if item.last_confirmed else None, item.id),
        )
        ev = ReviewEvent(id=new_id("rev"), item_id=item.id, action=action,
                         changed_fields=changed, seconds_on_item=seconds_on_item,
                         was_flagged=item.unsupported_at_draft, at=self.clock())
        self.con.execute(
            "insert into review_events(id, item_id, action, changed_fields, seconds_on_item,"
            " was_flagged, at) values (?,?,?,?,?,?,?)",
            (ev.id, ev.item_id, ev.action, json.dumps(changed), ev.seconds_on_item,
             int(ev.was_flagged), ev.at.isoformat()),
        )
        self._audit(item.owner_id, f"review_{action}", "item", item.id, ",".join(changed) or None)
        self.con.commit()
        return item

    # ---------- knowledge ----------

    def _supersede(self, old_id: str, new_id_: str) -> None:
        """The person said the new pipeline is how it works now, so the old one retires."""
        old = self.get_item(old_id)
        if old.status is not ItemStatus.confirmed:
            return
        self.con.execute("update items set status = ? where id = ?",
                         (ItemStatus.superseded.value, old.id))
        self._audit(old.owner_id, "superseded", "item", old.id, new_id_)

    def confirmed_items(self, owner_id: Optional[str] = None) -> list[Item]:
        sql = "select * from items where status = 'confirmed'"
        args: tuple = ()
        if owner_id:
            sql += " and owner_id = ?"
            args = (owner_id,)
        return [_row_to_item(r) for r in self.con.execute(sql + " order by created_at", args)]


def _row_to_question(row: sqlite3.Row) -> Question:
    return Question(
        id=row["id"], checkin_id=row["checkin_id"], qtype=QuestionType(row["qtype"]),
        entry_id=row["entry_id"],
        text=row["text"], target_topic_key=row["target_topic_key"],
        gap_reason=GapReason(row["gap_reason"]) if row["gap_reason"] else None,
        is_followup=bool(row["is_followup"]), parent_question_id=row["parent_question_id"],
        options=[AnswerOption.model_validate(o) for o in json.loads(row["options_json"])],
        allow_free_text=bool(row["allow_free_text"]),
    )


def _row_to_item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"], department=row["department"], owner_id=row["owner_id"],
        item_type=ItemType(row["item_type"]), topic_key=row["topic_key"],
        payload=PayloadAdapter.validate_json(row["payload_json"]),
        status=ItemStatus(row["status"]), visibility=Visibility(row["visibility"]),
        source_answer_id=row["source_answer_id"], source_quote=row["source_quote"],
        unsupported_at_draft=bool(row["unsupported_at_draft"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        last_confirmed=(datetime.fromisoformat(row["last_confirmed"]).date()
                        if row["last_confirmed"] else None),
        review_after_days=row["review_after_days"],
        replaces=row["replaces"], exception_to=row["exception_to"],
    )
