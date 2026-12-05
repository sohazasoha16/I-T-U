"""Evaluation metrics computed from stored data only."""
from __future__ import annotations

from .models import Item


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
