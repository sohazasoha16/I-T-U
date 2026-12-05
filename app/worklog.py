"""James writes bullet points; plain code works out which ones we already know about.

This is the front of the check-in. No question is invented: every one comes from a line
of the person's own log. Code decides new vs repeat (rule 1) by comparing the line with
what each confirmed item is called - no LLM, so it is deterministic and testable.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional, Sequence

from .models import EntryKind, EntryMatch, Item, WorkLogEntry
from .support import words

# A line matches when it uses most of the words we call the thing by.
MATCH_THRESHOLD = 0.6
_SUFFIXES = ("ing", "ed", "s")   # "s" last: services -> service, not servic


def stem(word: str) -> str:
    """Crude but predictable: deploy / deployed / deploying all land on the same stem."""
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def stems(text: str) -> set[str]:
    return {stem(w) for w in words(text)}


def entries_for_week(week: dict) -> list[WorkLogEntry]:
    """The person's log for a week, in the order they wrote it."""
    return [WorkLogEntry(id=e["id"], text=e["text"]) for e in week.get("work_log", [])]


def entries_from_text(text: str, prefix: str = "L") -> list[WorkLogEntry]:
    """Bullets typed or pasted into the screen, one per line."""
    out = []
    for index, line in enumerate(text.splitlines(), start=1):
        line = re.sub(r"^\s*[-*\u2022]\s*", "", line).strip()
        if line:
            out.append(WorkLogEntry(id=f"{prefix}{index}", text=line))
    return out


def name_of(item: Item) -> str:
    """What we call this item: the field a person would recognise it by."""
    data = item.payload.model_dump()
    for field in ("name", "system", "name_or_role"):
        if data.get(field):
            return str(data[field])
    return item.topic_key.split(".", 1)[-1].replace("_", " ")


def matchable(items: Iterable[Item]) -> list[Item]:
    """What a line can be about: confirmed knowledge, never a one-off exception."""
    return [i for i in items if i.exception_to is None]


def score(entry_text: str, item: Item) -> float:
    """How much of what we call the item appears in the line."""
    name = stems(name_of(item))
    if not name:
        return 0.0
    return len(name & stems(entry_text)) / len(name)


def match_entry(entry: WorkLogEntry, items: Sequence[Item]) -> EntryMatch:
    """Is this line something we already hold a procedure for?"""
    best: Optional[Item] = None
    best_score = 0.0
    for item in matchable(items):
        value = score(entry.text, item)
        if value > best_score:
            best, best_score = item, value
    if best is None or best_score < MATCH_THRESHOLD:
        return EntryMatch(entry=entry, kind=EntryKind.new, score=best_score)
    return EntryMatch(entry=entry, kind=EntryKind.repeat, item_id=best.id,
                      topic_key=best.topic_key, subject=name_of(best), score=best_score)


def match_entries(entries: Iterable[WorkLogEntry], items: Sequence[Item]) -> list[EntryMatch]:
    return [match_entry(e, items) for e in entries]
