"""Run James's week 1 end to end from fixtures: python -m app.demo"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .db import add_user, connect
from .llm import FixtureLLM
from .metrics import facts_recovered
from .service import CheckinService

ROOT = Path(__file__).resolve().parent.parent


def run_week(svc: CheckinService, persona: dict, week: dict, verbose: bool = True):
    user = persona["persona"]
    chk = svc.start_checkin(user["user_id"], week["week_index"])
    for scripted in week["scripted_answers"]:
        if "Winter2026!" in scripted["text"]:
            continue  # secrets are handled in step 3
        q = svc.ask(chk, scripted["gap"], user["role"])
        _, items = svc.answer(chk, q, scripted["text"], user["role"])
        if verbose:
            print(f"Q: {q.text}\nA: {scripted['text'][:70]}...")
        for it in items:
            svc.review(it.id, "approve")
            if verbose:
                print(f"   confirmed {it.topic_key}: {it.payload.model_dump(exclude_none=True)}")
    svc.finish_checkin(chk)


def main() -> None:
    persona = json.loads((ROOT / "data" / "persona_james.json").read_text())
    week = persona["weeks"][0]
    clock = lambda: datetime.fromisoformat(week["date"] + "T09:00:00")  # noqa: E731
    con = connect()
    u = persona["persona"]
    add_user(con, u["user_id"], u["name"], u["role"], persona["department"])
    svc = CheckinService(con, FixtureLLM(), clock)
    run_week(svc, persona, week)
    got = facts_recovered(svc.confirmed_items(), persona["planted_facts"])
    print(f"\nPlanted facts recovered after week 1: {sorted(got)}")


if __name__ == "__main__":
    main()
