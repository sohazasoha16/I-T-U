"""The confirm screen's logic. No UI framework here, so it can be tested.

Rule 2 of CLAUDE.md: nothing is knowledge until a person confirms it. This module
turns a draft into something a person can judge in a few seconds - the question they
were asked, their own words, and the fields the AI filled in - and records what they
decided. Anti-rubber-stamping: a field whose words are not backed by the answer is
flagged (see app/support.py), so it has to be read rather than waved through.
"""
from __future__ import annotations

from typing import Iterable, Optional

from .gaps import KEY_FIELDS
from .models import DraftCard, DraftField, Item, ItemStatus, ReviewProgress
from .redaction import REVIEW_NOTE
from .service import CheckinService
from .support import IDENTITY_FIELDS, supported, unsupported_fields, words  # noqa: F401


class ConfirmScreen:
    """Read the drafts waiting for a person, and record approve / edit / reject."""

    def __init__(self, svc: CheckinService):
        self.svc = svc

    # ---------- reading ----------

    def pending(self, owner_id: str) -> list[DraftCard]:
        rows = self.svc.con.execute(
            "select id from items where owner_id = ? and status = 'draft' order by rowid",
            (owner_id,))
        return [self.card(r["id"]) for r in rows]

    def card(self, item_id: str) -> DraftCard:
        item = self.svc.get_item(item_id)
        row = self.svc.con.execute(
            "select a.text as answer_text, a.redacted as redacted, q.text as question_text"
            " from answers a join questions q on q.id = a.question_id where a.id = ?",
            (item.source_answer_id,)).fetchone()
        answer_text = row["answer_text"] if row else ""
        redacted = bool(row["redacted"]) if row else False
        key_fields = KEY_FIELDS.get(item.item_type.value, [])
        unsupported = unsupported_fields(item.payload, answer_text)
        data = item.payload.model_dump(mode="json")

        fields = []
        for name in item.payload.__class__.model_fields:
            if name == "type":
                continue
            value = data.get(name)
            is_list = isinstance(value, list)
            shown = "\n".join(str(v) for v in value) if is_list else value
            fields.append(DraftField(
                name=name,
                value=None if shown is None else str(shown),
                is_list=is_list,
                is_empty=not value and value != 0,
                is_key_field=name in key_fields,
                unsupported=name in unsupported,
            ))
        return DraftCard(
            item_id=item.id, topic_key=item.topic_key,
            label=self._label(item), item_type=item.item_type, status=item.status,
            fields=fields, editable_fields=[f.name for f in fields],
            question_text=row["question_text"] if row else "",
            source_quote=item.source_quote, answer_text=answer_text,
            answer_redacted=redacted, redaction_note=REVIEW_NOTE if redacted else None,
            unsupported_fields=unsupported,
            key_fields_missing=[f.name for f in fields if f.is_key_field and f.is_empty],
        )

    def _label(self, item: Item) -> str:
        entry = self.svc._entry(item.topic_key)
        if entry:
            return entry.label
        return item.topic_key.split(".", 1)[-1].replace("_", " ").capitalize()

    def progress(self, owner_id: str) -> ReviewProgress:
        counts = {r["status"]: r["n"] for r in self.svc.con.execute(
            "select status, count(*) n from items where owner_id = ? group by status",
            (owner_id,))}
        events = {r["action"]: r["n"] for r in self.svc.con.execute(
            "select e.action, count(*) n from review_events e join items i on i.id = e.item_id"
            " where i.owner_id = ? group by e.action", (owner_id,))}
        reviewed = sum(events.values())
        pending = counts.get("draft", 0)
        return ReviewProgress(
            pending=pending, confirmed=counts.get("confirmed", 0),
            rejected=counts.get("rejected", 0), edited=events.get("edit", 0),
            reviewed=reviewed, done=pending == 0 and reviewed > 0,
        )

    # ---------- deciding ----------

    def approve(self, item_id: str, seconds_on_item: Optional[float] = None) -> Item:
        return self.svc.review(item_id, "approve", seconds_on_item=seconds_on_item)

    def reject(self, item_id: str, seconds_on_item: Optional[float] = None) -> Item:
        return self.svc.review(item_id, "reject", seconds_on_item=seconds_on_item)

    def edit(self, item_id: str, edits: dict, seconds_on_item: Optional[float] = None) -> Item:
        """Save the person's wording. A blank box clears the field, and a form that
        came back unchanged is an approval, not an edit."""
        item = self.svc.get_item(item_id)
        data = item.payload.model_dump(mode="json")
        changed: dict = {}
        for name, value in edits.items():
            if name == "type" or name not in data:
                raise ValueError(f"cannot edit {name!r} on a {item.item_type.value} item")
            if isinstance(data.get(name), list) and isinstance(value, str):
                value = [line.strip() for line in value.splitlines() if line.strip()]
            elif isinstance(value, str):
                value = value.strip() or None
            if data.get(name) != value:
                changed[name] = value
        if not changed:
            return self.approve(item_id, seconds_on_item=seconds_on_item)
        return self.svc.review(item_id, "edit", edits=changed, seconds_on_item=seconds_on_item)

    def decide(self, item_id: str, action: str, edits: Optional[dict] = None,
               seconds_on_item: Optional[float] = None) -> Item:
        if action == "edit":
            return self.edit(item_id, edits or {}, seconds_on_item)
        if action in ("approve", "reject"):
            return getattr(self, action)(item_id, seconds_on_item)
        raise ValueError(f"unknown action {action!r}")


def known_items(svc: CheckinService, owner_id: str, topic_key: str) -> list[Item]:
    """What we already hold on a topic. A person cannot re-confirm what they cannot see,
    so a repeat question shows this next to the "same as usual" option."""
    return [i for i in svc.items_for(owner_id)
            if i.topic_key == topic_key
            and i.status in (ItemStatus.confirmed, ItemStatus.stale)]


def cards_needing_a_second_look(cards: Iterable[DraftCard]) -> list[DraftCard]:
    """Drafts where the AI went beyond the answer. Used by the report and the metrics."""
    return [c for c in cards if c.unsupported_fields]
