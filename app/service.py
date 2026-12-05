"""The check-in workflow: ask, answer, draft, review, save.

Plain code decides what happens and what is allowed. The LLM only phrases
questions and extracts drafts. Only confirmed items count as knowledge.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Annotated, Callable, Optional

from pydantic import Field, TypeAdapter

from .db import new_id
from .llm import LLM
from .models import (
    Answer, Checkin, Gap, GapReason, Item, ItemStatus, ItemType, Payload,
    Question, QuestionRequest, QuestionType, ReviewEvent, Visibility,
    ExtractionRequest,
)

PayloadAdapter = TypeAdapter(Annotated[Payload, Field(discriminator="type")])
Clock = Callable[[], datetime]


class CheckinService:
    def __init__(self, con: sqlite3.Connection, llm: LLM, clock: Clock = datetime.now):
        self.con = con
        self.llm = llm
        self.clock = clock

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
        req = QuestionRequest(role=role, week_index=checkin.week_index,
                              gap=Gap(topic_key=topic_key, reason=reason, priority=3), qtype=qtype)
        text = self.llm.phrase_question(req).text
        q = Question(id=new_id("q"), checkin_id=checkin.id, qtype=qtype, text=text,
                     target_topic_key=topic_key, gap_reason=reason)
        self.con.execute(
            "insert into questions(id, checkin_id, qtype, text, target_topic_key, gap_reason,"
            " is_followup, parent_question_id) values (?,?,?,?,?,?,?,?)",
            (q.id, q.checkin_id, q.qtype.value, q.text, q.target_topic_key, reason.value, 0, None),
        )
        self.con.execute("update checkins set n_questions = n_questions + 1 where id = ?",
                         (checkin.id,))
        self.con.commit()
        return q

    def answer(self, checkin: Checkin, question: Question, text: str, role: str
               ) -> tuple[Answer, list[Item]]:
        """Store the answer, extract draft items, store them as drafts."""
        resp = self.llm.extract(ExtractionRequest(
            role=role, question_text=question.text, answer_text=text))
        a = Answer(id=new_id("ans"), checkin_id=checkin.id, question_id=question.id,
                   text=text, substance_score=resp.substance_score)
        self.con.execute(
            "insert into answers(id, checkin_id, question_id, text, redacted, substance_score)"
            " values (?,?,?,?,?,?)",
            (a.id, a.checkin_id, a.question_id, a.text, 0, a.substance_score),
        )
        items = []
        for d in resp.items:
            item = Item(
                id=new_id("itm"), owner_id=checkin.owner_id,
                item_type=ItemType(d.payload.type), topic_key=d.topic_key,
                payload=d.payload, status=ItemStatus.draft, visibility=Visibility.private,
                source_answer_id=a.id, source_quote=d.source_quote, created_at=self.clock(),
            )
            self.con.execute(
                "insert into items(id, department, owner_id, item_type, topic_key, payload_json,"
                " status, visibility, source_answer_id, source_quote, is_planted_wrong, created_at,"
                " review_after_days) values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item.id, item.department, item.owner_id, item.item_type.value, item.topic_key,
                 item.payload.model_dump_json(), item.status.value, item.visibility.value,
                 item.source_answer_id, item.source_quote, 0, item.created_at.isoformat(),
                 item.review_after_days),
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

        self.con.execute(
            "update items set status=?, payload_json=?, last_confirmed=? where id=?",
            (item.status.value, item.payload.model_dump_json(),
             item.last_confirmed.isoformat() if item.last_confirmed else None, item.id),
        )
        ev = ReviewEvent(id=new_id("rev"), item_id=item.id, action=action,
                         changed_fields=changed, seconds_on_item=seconds_on_item,
                         was_planted_wrong=False, at=self.clock())
        self.con.execute(
            "insert into review_events(id, item_id, action, changed_fields, seconds_on_item,"
            " was_planted_wrong, at) values (?,?,?,?,?,?,?)",
            (ev.id, ev.item_id, ev.action, json.dumps(changed), ev.seconds_on_item, 0,
             ev.at.isoformat()),
        )
        self._audit(item.owner_id, f"review_{action}", "item", item.id, ",".join(changed) or None)
        self.con.commit()
        return item

    # ---------- knowledge ----------

    def confirmed_items(self, owner_id: Optional[str] = None) -> list[Item]:
        sql = "select * from items where status = 'confirmed'"
        args: tuple = ()
        if owner_id:
            sql += " and owner_id = ?"
            args = (owner_id,)
        return [_row_to_item(r) for r in self.con.execute(sql + " order by created_at", args)]


def _row_to_item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"], department=row["department"], owner_id=row["owner_id"],
        item_type=ItemType(row["item_type"]), topic_key=row["topic_key"],
        payload=PayloadAdapter.validate_json(row["payload_json"]),
        status=ItemStatus(row["status"]), visibility=Visibility(row["visibility"]),
        source_answer_id=row["source_answer_id"], source_quote=row["source_quote"],
        is_planted_wrong=bool(row["is_planted_wrong"]),
        created_at=datetime.fromisoformat(row["created_at"]),
        last_confirmed=(datetime.fromisoformat(row["last_confirmed"]).date()
                        if row["last_confirmed"] else None),
        review_after_days=row["review_after_days"],
    )
