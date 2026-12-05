"""The weekly check-in screen: streamlit run scripts/confirm_app.py

Two steps, in order. First the week's questions, where most answers are one click
("same as usual") and the box is there for anything the options do not cover. Then the
drafts, one at a time, with the person's own words next to them. A thin view over
app/review.py and app/service.py - no decisions are made in here.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.demo import log_answer_for, week_session  # noqa: E402
from app.llm import MissingFixture  # noqa: E402
from app.models import AnswerOutcome  # noqa: E402
from app.report import build_report, render_markdown  # noqa: E402
from app.review import ConfirmScreen, known_items  # noqa: E402
from app.worklog import entries_for_week  # noqa: E402

FREE_TEXT = "__free__"
TYPE_LABELS = {"access": "Access", "resource": "Resource", "person": "Person"}
FIELD_LABELS = {
    "steps": "Steps",
    "system": "System", "who_grants": "Who grants it", "how_to_request": "How to request it",
    "typical_wait": "Typical wait", "renewal_date": "Renewal date (YYYY-MM-DD)",
    "renewal_note": "Renewal note", "credential_pointer": "Where the credential lives",
    "name": "Name", "url": "Link", "purpose": "What it is for",
    "when_to_use": "When to use it", "known_catch": "Known catch",
    "name_or_role": "Name or role", "topic": "What they help with",
    "how_to_reach": "How to reach them", "best_time": "Best time / timing",
}


def get_session(week_index: int):
    """One check-in per week, kept across Streamlit reruns."""
    key = f"session_week_{week_index}"
    if key not in st.session_state:
        svc, persona, checkin = week_session(week_index)
        st.session_state[key] = (svc, persona, checkin, ConfirmScreen(svc))
    return st.session_state[key]


def label_for(svc, topic_key: str) -> str:
    entry = svc._entry(topic_key)
    return entry.label if entry else topic_key.split(".", 1)[-1].replace("_", " ").capitalize()


def field_label(name: str) -> str:
    return FIELD_LABELS.get(name, name.replace("_", " ").capitalize())


def seconds_on(item_id: str) -> float:
    started = st.session_state.setdefault("opened_at", {}).setdefault(item_id, time.time())
    return round(time.time() - started, 1)


# ---------------------------------------------------------------- step 1: the questions

def log_line(persona, checkin, entry_id):
    for entry in entries_for_week(
            next(w for w in persona["weeks"] if w["week_index"] == checkin.week_index)):
        if entry.id == entry_id:
            return entry.text
    return None


def draw_question(svc, persona, checkin, question) -> None:
    user = persona["persona"]
    line = log_line(persona, checkin, question.entry_id)
    if line:
        st.caption("From your log this week")
        st.info(line)
    st.subheader(question.text)

    held = known_items(svc, user["user_id"], question.target_topic_key)
    if held:
        with st.expander("What we have written down so far", expanded=True):
            for item in held:
                for name, value in item.payload.model_dump(exclude_none=True).items():
                    if name == "type":
                        continue
                    if isinstance(value, list):
                        # one markdown block, or every line renders as "1."
                        steps = "\n".join(f"{n}. {step}"
                                          for n, step in enumerate(value, start=1))
                        st.markdown(f"**{field_label(name)}**\n\n{steps}")
                    else:
                        st.markdown(f"- **{field_label(name)}**: {value}")
                if item.last_confirmed:
                    st.caption(f"You last confirmed this on {item.last_confirmed}.")

    # Choices are for something we have done before. A first line has nothing to
    # compare itself to, so it is just a box.
    by_key = {o.key: o for o in question.options}
    picked = FREE_TEXT
    if question.options:
        picked = st.radio("How did it go?", [o.key for o in question.options],
                          format_func=lambda key: by_key[key].label,
                          key=f"pick_{question.id}", index=0)
    option = by_key.get(picked)
    prompt = option.comment_prompt if option else "In your own words"

    # The box starts with what James wrote that week, so the demo has words to work
    # with. Keyed by option, so switching choice gives a clean box.
    box_key = f"words_{question.id}_{picked}"
    wants_words = picked == FREE_TEXT or (option and option.comment_required)
    if box_key not in st.session_state:
        suggestion = log_answer_for(persona, checkin.week_index, question.entry_id)
        st.session_state[box_key] = suggestion if (wants_words and suggestion) else ""
    words = st.text_area(prompt, key=box_key, height=140 if wants_words else 90,
                         placeholder="" if wants_words else "optional")

    if option and option.outcome is AnswerOutcome.reconfirm and not held:
        st.info("There is nothing recorded for this one yet, so there is nothing to "
                "re-confirm. Write a line instead.")

    if st.button("Send", key=f"send_{question.id}", type="primary"):
        try:
            if picked == FREE_TEXT:
                result = svc.respond(checkin, question, user["role"], text=words)
            else:
                result = svc.respond(checkin, question, user["role"],
                                     option_key=picked, comment=words)
        except MissingFixture:
            st.error("This offline demo has no model behind it, so an answer it has not "
                     "seen before cannot be read. Leave the suggested text as it is.")
            return
        except ValueError as problem:
            st.warning(str(problem))
            return
        if result.reconfirmed:
            st.toast(f"Re-confirmed {len(result.reconfirmed)} item(s) - nothing to retype.")
        # Something changed? Then one more question decides what the guide keeps.
        follow = svc.decision_question(question)
        if follow is not None:
            svc.ask_planned(checkin, follow, user["role"])
        st.session_state.pop(box_key, None)
        st.rerun()


# ---------------------------------------------------------------- step 2: the drafts

def draw_card(screen, card) -> None:
    st.subheader(f"{TYPE_LABELS.get(card.item_type.value, '')}: {card.label}")
    st.caption(f"We asked: {card.question_text}")
    st.markdown("**You said**")
    st.info(card.source_quote)
    with st.expander("Show the whole answer"):
        st.write(card.answer_text)
    if card.answer_redacted:
        st.warning(card.redaction_note, icon=":material/key_off:")
    if card.unsupported_fields:
        names = ", ".join(field_label(f) for f in card.unsupported_fields)
        st.error(f"Read this one again: {names} is not in what you said.", icon=":material/flag:")
    if card.key_fields_missing:
        names = ", ".join(field_label(f) for f in card.key_fields_missing)
        st.caption(f"Still blank, and the next person will need it: {names}")

    st.markdown("**What we wrote down** - change anything that is not right")
    edits = {}
    for field in card.fields:
        label = field_label(field.name)
        if field.unsupported:
            label += "  (check this)"
        elif field.is_key_field:
            label += "  (important)"
        if field.is_list:
            edits[field.name] = st.text_area(
                label + "  (one per line)", value=field.value or "",
                key=f"{card.item_id}_{field.name}", height=140,
                placeholder="one step per line")
        else:
            edits[field.name] = st.text_input(
                label, value=field.value or "", key=f"{card.item_id}_{field.name}",
                placeholder="leave blank if you do not know")

    spent = seconds_on(card.item_id)
    left, middle, right = st.columns(3)
    if left.button("Save and confirm", key=f"save_{card.item_id}", type="primary"):
        screen.edit(card.item_id, edits, seconds_on_item=spent)
        st.rerun()
    if middle.button("Looks right as it is", key=f"ok_{card.item_id}"):
        screen.approve(card.item_id, seconds_on_item=spent)
        st.rerun()
    if right.button("Not right - drop it", key=f"no_{card.item_id}"):
        screen.reject(card.item_id, seconds_on_item=spent)
        st.rerun()


# ---------------------------------------------------------------- the page

def pending_drafts(screen, owner_id) -> int:
    return screen.progress(owner_id).pending


def main() -> None:
    st.set_page_config(page_title="Weekly knowledge check-in", page_icon=":material/task_alt:")
    st.title("Your weekly check-in")
    st.caption("You wrote what you did. These questions are about those lines, nothing else.")

    with st.sidebar:
        st.header("This check-in")
        week_index = st.selectbox("Week", [1, 2, 3, 4], index=0)
    svc, persona, checkin, screen = get_session(week_index)
    user = persona["persona"]
    owner_id = user["user_id"]
    waiting = svc.unanswered(checkin.id)
    asked = len(svc.questions_of(checkin.id))
    progress = screen.progress(owner_id)

    with st.sidebar:
        week = next(w for w in persona["weeks"] if w["week_index"] == week_index)
        with st.expander("Your log this week", expanded=not pending_drafts(screen, owner_id)):
            for entry in entries_for_week(week):
                st.markdown(f"- {entry.text}")
        st.metric("Questions left", len(waiting))
        st.metric("Drafts to confirm", progress.pending)
        st.caption(f"{progress.confirmed} confirmed, {progress.edited} edited, "
                   f"{progress.rejected} dropped")
        st.divider()
        st.caption("Nothing is saved as knowledge until you confirm it. Your edits are the "
                   "record; the AI only drafted these from your own words.")

    st.caption(f"{user['name']} - {user['role']} - {persona['org']} (all data is fictional)")

    if waiting:
        st.progress((asked - len(waiting)) / max(1, asked),
                    text=f"{len(waiting)} of {asked} questions left")
        with st.container(border=True):
            draw_question(svc, persona, checkin, waiting[0])
        if len(waiting) > 1:
            nexts = [log_line(persona, checkin, q.entry_id) or label_for(svc,
                     q.target_topic_key) for q in waiting[1:]]
            st.caption("Next up: " + " / ".join(n[:60] for n in nexts))
        return

    pending = screen.pending(owner_id)
    if pending:
        st.subheader("Now confirm what we understood")
        st.progress(progress.reviewed / max(1, progress.reviewed + progress.pending),
                    text=f"{progress.pending} left to confirm")
        with st.container(border=True):
            draw_card(screen, pending[0])
        if len(pending) > 1:
            st.caption(f"Next up: {', '.join(c.label for c in pending[1:])}")
        return

    st.success("That is this week's check-in done. Nothing was saved that you did not confirm.")
    if not checkin.finished_at:
        svc.finish_checkin(checkin)
        checkin.finished_at = svc.clock()
    report = build_report(svc, checkin)
    markdown = render_markdown(report)
    st.markdown(markdown)
    st.download_button("Download this report", markdown,
                       file_name=f"check-in-week-{report.week_index}.md",
                       mime="text/markdown")
    with st.expander("The guide as it stands"):
        for item in svc.confirmed_items(owner_id):
            st.markdown(f"**{label_for(svc, item.topic_key)}**")
            st.json(item.payload.model_dump(exclude_none=True), expanded=False)


main()
