"""The gap finder. Plain code decides what is missing, vague, stale or new.

No LLM here: given the stored items, the role checklist and today's date, this
returns the gaps in the order they are worth asking about. Rule 1 of CLAUDE.md.
"""
from __future__ import annotations

from datetime import date
from typing import Iterable, Sequence

from .models import ChecklistEntry, Gap, GapReason, Item, ItemStatus

# The optional fields a successor cannot act without. A confirmed item that is
# missing one of these is 'vague' and worth one more question.
KEY_FIELDS: dict[str, list[str]] = {
    "access": ["who_grants"],
    "resource": ["purpose"],
    "person": ["how_to_reach"],
    "procedure": ["steps"],   # a procedure with no steps is not a procedure
}

# A stale item is a correctness risk, so it is asked before an unknown topic.
REASON_RANK = {
    GapReason.stale: 0,
    GapReason.repeat: 1,
    GapReason.missing: 2,
    GapReason.vague: 3,
    GapReason.new: 4,
}

NEW_TOPIC_PRIORITY = 3


def load_checklist(persona: dict) -> list[ChecklistEntry]:
    return [ChecklistEntry.model_validate(c) for c in persona["role_checklist"]]


def is_stale(item: Item, today: date) -> bool:
    """Past its review window. An item that was never confirmed is not stale, it is a draft."""
    if item.status is ItemStatus.stale:
        return True
    if item.status is not ItemStatus.confirmed or item.last_confirmed is None:
        return False
    return (today - item.last_confirmed).days > item.review_after_days


def missing_key_fields(items: Sequence[Item]) -> list[str]:
    """Key fields that no item for this topic fills in."""
    if not items:
        return []
    fields = KEY_FIELDS.get(items[0].item_type.value, [])
    out = []
    for field in fields:
        if all(not getattr(it.payload, field, None) for it in items):
            out.append(field)
    return out


def find_gaps(items: Iterable[Item], checklist: Sequence[ChecklistEntry], today: date,
              mentioned_topic_keys: Iterable[str] = ()) -> list[Gap]:
    """The gaps worth asking about, best first.

    - missing: nothing usable is known about a checklist topic (a rejected item counts as nothing)
    - vague:   a confirmed item exists but a key field is empty
    - stale:   a confirmed item is past its review window
    - new:     the person mentioned a topic that is not on the checklist and has no item
    An unreviewed draft suppresses the gap: the question was already asked, it is waiting
    for the person to confirm it, and nothing is re-asked while that is pending.
    """
    by_topic: dict[str, list[Item]] = {}
    for it in items:
        by_topic.setdefault(it.topic_key, []).append(it)

    gaps: list[Gap] = []
    for entry in checklist:
        group = by_topic.get(entry.topic_key, [])
        if any(i.status is ItemStatus.draft for i in group):
            continue
        live = [i for i in group if i.status in (ItemStatus.confirmed, ItemStatus.stale)]
        if not live:
            gaps.append(Gap(topic_key=entry.topic_key, reason=GapReason.missing,
                            priority=entry.priority, note=entry.label))
            continue
        overdue = [i for i in live if is_stale(i, today)]
        if overdue:
            last = max((i.last_confirmed for i in overdue if i.last_confirmed), default=None)
            gaps.append(Gap(topic_key=entry.topic_key, reason=GapReason.stale,
                            priority=entry.priority,
                            note=f"last confirmed {last.isoformat()}" if last else entry.label))
            continue
        empty = missing_key_fields(live)
        if empty:
            gaps.append(Gap(topic_key=entry.topic_key, reason=GapReason.vague,
                            priority=max(1, entry.priority - 1), note=entry.label,
                            missing_fields=empty))

    known_topics = {e.topic_key for e in checklist}
    for topic in dict.fromkeys(mentioned_topic_keys):
        if topic in known_topics or by_topic.get(topic):
            continue
        gaps.append(Gap(topic_key=topic, reason=GapReason.new, priority=NEW_TOPIC_PRIORITY,
                        note="mentioned in an answer, nothing recorded yet"))

    return sort_gaps(gaps)


def sort_gaps(gaps: Iterable[Gap]) -> list[Gap]:
    return sorted(gaps, key=lambda g: (-g.priority, REASON_RANK[g.reason], g.topic_key))
