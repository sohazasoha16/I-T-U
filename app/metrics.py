"""Evaluation metrics computed from stored data only.

Rule 8: report only numbers these functions produce. Nothing here estimates, and a rate
over an empty sample is None, not zero.
"""
from __future__ import annotations

import json
from typing import Optional, Sequence

from .models import ChecklistEntry, Coverage, Item, ReviewQuality


def facts_recovered(confirmed: list[Item], planted_facts: list[dict]) -> set[str]:
    """A planted fact counts as recovered when a confirmed item for its topic
    contains every keyword in its structured payload (not just in the raw answer)."""
    by_topic: dict[str, list[str]] = {}
    for it in confirmed:
        by_topic.setdefault(it.topic_key, []).append(it.payload.model_dump_json().lower())
    recovered = set()
    for f in planted_facts:
        blobs = by_topic.get(f["topic_key"], [])
        if any(all(k.lower() in blob for k in f["keywords"]) for blob in blobs):
            recovered.add(f["id"])
    return recovered


def questions_per_week(con) -> dict[int, int]:
    rows = con.execute(
        "select week_index, sum(n_questions) n from checkins group by week_index order by 1")
    return {r["week_index"]: r["n"] for r in rows}


def review_quality(con, checkin_id: Optional[str] = None) -> ReviewQuality:
    """What the person did with the drafts they were shown.

    Nothing here is staged: these are real decisions on real drafts. `flagged` counts the
    drafts where the model wrote something the answer did not back up, and
    `flagged_changed` how many of those the person edited or rejected.
    """
    sql = ("select e.action, e.was_flagged, count(*) n from review_events e"
           " join items i on i.id = e.item_id where 1 = 1")
    args: tuple = ()
    if checkin_id:
        sql += (" and i.source_answer_id in"
                " (select id from answers where checkin_id = ?)")
        args = (checkin_id,)
    counted = {"approve": "approved", "edit": "edited", "reject": "rejected"}
    quality = ReviewQuality()
    for row in con.execute(sql + " group by e.action, e.was_flagged", args):
        n, action, flagged = row["n"], row["action"], bool(row["was_flagged"])
        name = counted[action]
        quality.reviewed += n
        setattr(quality, name, getattr(quality, name) + n)
        if flagged:
            quality.flagged += n
            if action in ("edit", "reject"):
                quality.flagged_changed += n
    return quality


def coverage(confirmed: Sequence[Item], checklist: Sequence[ChecklistEntry]) -> Coverage:
    """How much of the role checklist the guide now answers."""
    topics = {i.topic_key for i in confirmed}
    return Coverage(covered=sum(1 for c in checklist if c.topic_key in topics),
                    total=len(checklist))


def one_click_answers(con, checkin_id: Optional[str] = None) -> int:
    """Answers given by picking an option, with nothing typed at all."""
    sql = ("select a.text, a.option_key, q.options_json from answers a"
           " join questions q on q.id = a.question_id where a.option_key is not null")
    args: tuple = ()
    if checkin_id:
        sql += " and a.checkin_id = ?"
        args = (checkin_id,)
    clicks = 0
    for row in con.execute(sql, args):
        for option in json.loads(row["options_json"]):
            if option["key"] == row["option_key"] and option["label"] == row["text"]:
                clicks += 1
                break
    return clicks
