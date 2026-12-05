"""The weekly check-in screen: streamlit run scripts/confirm_app.py

Three steps, in order:
  1. Your week   - the person hands in their own log, typed or uploaded
  2. Questions   - one per line of that log, with back and forth between them
  3. Confirm     - the drafts, in their own words, before anything is kept

A thin view over app/service.py and app/review.py. No decisions are made in here.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.demo import log_answer_for, log_text_for, week_session  # noqa: E402
from app.llm import MissingFixture  # noqa: E402
from app.models import AnswerOutcome  # noqa: E402
from app.report import build_report, render_markdown  # noqa: E402
from app.review import ConfirmScreen, known_items  # noqa: E402
from app.worklog import entries_from_text  # noqa: E402

FREE_TEXT = "__free__"
STEPS = ("Your week", "Questions", "Confirm")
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

STYLE = """
<style>
  .block-container { max-width: 48rem; padding-top: 2.2rem; padding-bottom: 4rem; }
  h1 { font-size: 1.9rem !important; letter-spacing: -0.02em; margin-bottom: .2rem; }
  h2 { font-size: 1.3rem !important; letter-spacing: -0.01em; }
  h3 { font-size: 1.05rem !important; font-weight: 600; }
  .steps { display: flex; gap: .4rem; margin: .1rem 0 1.6rem; font-size: .78rem; }
  .steps span { padding: .2rem .7rem; border-radius: 999px; opacity: .45;
                border: 1px solid rgba(255,255,255,.18); white-space: nowrap; }
  .steps .done { opacity: .7; }
  .steps .current { opacity: 1; border-color: #7c9cf5; color: #cfdaff;
                    background: rgba(124,156,245,.12); }
  .line { border-left: 3px solid #7c9cf5; padding: .1rem 0 .1rem .8rem;
          margin: .1rem 0 1rem; font-size: 1.1rem; line-height: 1.5; }
  .held { font-size: .9rem; opacity: .82; line-height: 1.55; }
  .held ol { margin: .2rem 0 .4rem 1.1rem; padding: 0; }
  .ask { font-size: 1.02rem; opacity: .92; margin-bottom: .9rem; }
  .eyebrow { font-size: .72rem; text-transform: uppercase; letter-spacing: .09em;
             opacity: .45; margin-bottom: .3rem; }
  .quiet { font-size: .88rem; opacity: .7; }
  .where { text-align: center; opacity: .55; font-size: .85rem; padding-top: .5rem; }
  footer, #MainMenu { visibility: hidden; }
</style>
"""


# ---------------------------------------------------------------- small helpers

def field_label(name: str) -> str:
    return FIELD_LABELS.get(name, name.replace("_", " ").capitalize())


def seconds_on(item_id: str) -> float:
    started = st.session_state.setdefault("opened_at", {}).setdefault(item_id, time.time())
    return round(time.time() - started, 1)


def get_session(week_index: int):
    """Earlier weeks already in the guide; this week waits for the person's log."""
    key = f"session_week_{week_index}"
    if key not in st.session_state:
        svc, persona, checkin = week_session(week_index, ask_log=False)
        st.session_state[key] = (svc, persona, checkin, ConfirmScreen(svc))
    return st.session_state[key]


def stepper(current: int) -> None:
    pills = []
    for index, name in enumerate(STEPS):
        state = "current" if index == current else ("done" if index < current else "")
        pills.append(f'<span class="{state}">{index + 1}. {name}</span>')
    st.markdown(f'<div class="steps">{"".join(pills)}</div>', unsafe_allow_html=True)


def quote(text: str) -> None:
    st.markdown(f'<div class="line">{text}</div>', unsafe_allow_html=True)


def eyebrow(text: str) -> None:
    st.markdown(f'<div class="eyebrow">{text}</div>', unsafe_allow_html=True)


def entry_text_of(checkin, question) -> str:
    """The line this question is about, as the person wrote it."""
    for entry in st.session_state.get(f"log_{checkin.id}", []):
        if entry.id == question.entry_id:
            return entry.text
    return ""


# ---------------------------------------------------------------- 1. your week

def draw_log_form(svc, persona, checkin) -> None:
    st.markdown("## What did you do this week?")
    st.markdown('<div class="ask">One line per thing. Every question comes from these '
                'lines, so write them the way you would tell a colleague.</div>',
                unsafe_allow_html=True)

    key = f"draft_log_{checkin.id}"
    uploaded = st.file_uploader("Upload it instead (.txt or .md)", type=["txt", "md"])
    if uploaded is not None:
        st.session_state[key] = uploaded.getvalue().decode("utf-8", errors="replace")
    if key not in st.session_state:
        st.session_state[key] = log_text_for(persona, checkin.week_index)
    text = st.text_area("Your week", key=key, height=210, label_visibility="collapsed",
                        placeholder="- deployed the search service to staging")

    entries = entries_from_text(text)
    start, count = st.columns([1, 2])
    if start.button("Start the check-in", type="primary", disabled=not entries,
                    use_container_width=True):
        st.session_state[f"log_{checkin.id}"] = entries
        svc.ask_week_from_log(checkin, entries, persona["persona"]["role"])
        st.rerun()
    count.markdown(f'<div class="where">{len(entries)} line(s), so {len(entries)} '
                   f'question(s)</div>', unsafe_allow_html=True)


# ---------------------------------------------------------------- 2. questions

def draw_questions(svc, persona, checkin) -> None:
    questions = svc.questions_of(checkin.id)
    unanswered = {q.id for q in svc.unanswered(checkin.id)}
    pos_key = f"pos_{checkin.id}"
    if pos_key not in st.session_state:
        st.session_state[pos_key] = next(
            (i for i, q in enumerate(questions) if q.id in unanswered), 0)
    position = max(0, min(st.session_state[pos_key], len(questions) - 1))
    question = questions[position]

    back, where, forward = st.columns([1, 3, 1])
    if back.button("Back", disabled=position == 0, use_container_width=True):
        st.session_state[pos_key] = position - 1
        st.rerun()
    where.markdown(f'<div class="where">Question {position + 1} of {len(questions)}'
                   f' - {len(questions) - len(unanswered)} answered</div>',
                   unsafe_allow_html=True)
    if forward.button("Next", disabled=position >= len(questions) - 1,
                      use_container_width=True):
        st.session_state[pos_key] = position + 1
        st.rerun()

    with st.container(border=True):
        if question.id in unanswered:
            draw_question(svc, persona, checkin, question, pos_key)
        else:
            draw_answered(svc, checkin, question)


def draw_answered(svc, checkin, question) -> None:
    eyebrow("answered")
    line = entry_text_of(checkin, question)
    if line:
        quote(line)
    answer = svc.answer_of(question.id)
    st.markdown(f'<div class="ask">{question.text}</div>', unsafe_allow_html=True)
    st.markdown(f'<div class="quiet">You said: {answer.text if answer else ""}</div>',
                unsafe_allow_html=True)


def draw_held(svc, persona, question) -> None:
    held = known_items(svc, persona["persona"]["user_id"], question.target_topic_key)
    if not held:
        return
    st.markdown("**What we do now**")
    for item in held:
        rows = []
        for name, value in item.payload.model_dump(exclude_none=True).items():
            if name == "type":
                continue
            if isinstance(value, list):
                steps = "".join(f"<li>{step}</li>" for step in value)
                rows.append(f"{field_label(name)}:<ol>{steps}</ol>")
            else:
                rows.append(f"{field_label(name)}: {value}")
        last = f"<br>Last confirmed {item.last_confirmed}." if item.last_confirmed else ""
        st.markdown(f'<div class="held">{"<br>".join(rows)}{last}</div>',
                    unsafe_allow_html=True)


def send(svc, persona, checkin, question, pos_key, option_key=None, words: str = "") -> None:
    """One answer, then move along."""
    try:
        if option_key is None:
            result = svc.respond(checkin, question, persona["persona"]["role"], text=words)
        else:
            result = svc.respond(checkin, question, persona["persona"]["role"],
                                 option_key=option_key, comment=words)
    except MissingFixture:
        st.error("This offline demo has no model behind it, so an answer it has not seen "
                 "before cannot be read. Leave the suggested text as it is.")
        return
    except ValueError as problem:
        st.warning(str(problem))
        return
    if result.reconfirmed:
        st.toast(f"Re-confirmed {len(result.reconfirmed)} item(s) - nothing retyped.")
    follow = svc.decision_question(question)
    if follow is not None:
        svc.ask_planned(checkin, follow, persona["persona"]["role"])
    st.session_state.pop(f"choice_{question.id}", None)
    st.session_state[pos_key] = min(position_of(svc, checkin, question) + 1,
                                    len(svc.questions_of(checkin.id)) - 1)
    st.rerun()


def position_of(svc, checkin, question) -> int:
    for index, q in enumerate(svc.questions_of(checkin.id)):
        if q.id == question.id:
            return index
    return 0


def draw_question(svc, persona, checkin, question, pos_key) -> None:
    line = entry_text_of(checkin, question)
    if line:
        eyebrow("from your log")
        quote(line)
    st.markdown(f'<div class="ask">{question.text}</div>', unsafe_allow_html=True)

    by_key = {o.key: o for o in question.options}
    choice_key = f"choice_{question.id}"

    # Something we already hold: what we do now, beside what happened this time.
    if question.options:
        held_col, pick_col = st.columns([1, 1], gap="medium")
        with held_col:
            draw_held(svc, persona, question)
        with pick_col:
            st.markdown("**This time**")
            for option in question.options:
                primary = option.outcome is AnswerOutcome.reconfirm
                if st.button(option.label, key=f"opt_{question.id}_{option.key}",
                             type="primary" if primary else "secondary",
                             use_container_width=True):
                    if primary:
                        send(svc, persona, checkin, question, pos_key,
                             option_key=option.key)
                    else:
                        st.session_state[choice_key] = option.key
                        st.rerun()

    picked = st.session_state.get(choice_key)
    option = by_key.get(picked) if picked else None
    if question.options and option is None:
        return   # waiting for them to pick

    box_key = f"words_{question.id}_{picked or FREE_TEXT}"
    if box_key not in st.session_state:
        suggestion = log_answer_for(persona, checkin.week_index, question.entry_id, line)
        st.session_state[box_key] = suggestion or ""
    prompt = option.comment_prompt if option else "In your own words"
    words = st.text_area(prompt, key=box_key, height=150)

    send_col, back_col = st.columns([1, 2])
    if send_col.button("Send", key=f"send_{question.id}", type="primary",
                       use_container_width=True):
        send(svc, persona, checkin, question, pos_key, option_key=picked, words=words)
    if option is not None and back_col.button("Pick something else",
                                              key=f"back_{question.id}", type="tertiary"):
        st.session_state.pop(choice_key, None)
        st.rerun()


# ---------------------------------------------------------------- 3. confirm

def draw_card(screen, card) -> None:
    eyebrow(f"{card.item_type.value} - drafted from your answer")
    st.markdown(f"## {card.label}")
    st.markdown("**You said**")
    quote(card.source_quote)
    with st.expander("Show the whole answer"):
        st.write(card.answer_text)
    if card.answer_redacted:
        st.warning(card.redaction_note, icon=":material/key_off:")
    if card.unsupported_fields:
        names = ", ".join(field_label(f) for f in card.unsupported_fields)
        st.warning(f"Read this one again: {names} is not in what you said.",
                   icon=":material/flag:")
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
    keep, save, drop = st.columns([1, 1, 1])
    if keep.button("Looks right", key=f"ok_{card.item_id}", type="primary",
                   use_container_width=True):
        screen.approve(card.item_id, seconds_on_item=spent)
        st.rerun()
    if save.button("Save my edits", key=f"save_{card.item_id}",
                   use_container_width=True):
        screen.edit(card.item_id, edits, seconds_on_item=spent)
        st.rerun()
    if drop.button("Drop it", key=f"no_{card.item_id}", type="tertiary",
                   use_container_width=True):
        screen.reject(card.item_id, seconds_on_item=spent)
        st.rerun()


# ---------------------------------------------------------------- the page

def draw_sidebar(persona, asked, waiting, progress) -> int:
    with st.sidebar:
        st.markdown("### This check-in")
        if asked:
            st.markdown(f'<div class="held">{len(asked) - len(waiting)} of {len(asked)}'
                        f' questions answered<br>{progress.pending} draft(s) to confirm'
                        f'<br>{progress.confirmed} confirmed, {progress.edited} edited,'
                        f' {progress.rejected} dropped</div>', unsafe_allow_html=True)
        else:
            st.caption("Hand in your week to begin.")
        st.divider()
        st.caption("Nothing is saved as knowledge until you confirm it. Your edits are "
                   "the record; the AI only drafted these from your own words.")
        st.divider()
        eyebrow("demo")
        weeks = [w["week_index"] for w in persona["weeks"]]
        current = st.session_state.get("week_index", 1)
        chosen = st.selectbox("Week", weeks, index=weeks.index(current),
                              label_visibility="collapsed")
        st.caption(f"{persona['persona']['name']} - {persona['persona']['role']}, "
                   f"{persona['org']}. All data is fictional.")
    return chosen


def main() -> None:
    st.set_page_config(page_title="Weekly knowledge check-in",
                       page_icon=":material/task_alt:")
    st.markdown(STYLE, unsafe_allow_html=True)

    week_index = st.session_state.get("week_index", 1)
    svc, persona, checkin, screen = get_session(week_index)
    owner_id = persona["persona"]["user_id"]
    asked = svc.questions_of(checkin.id)
    waiting = svc.unanswered(checkin.id)
    pending = screen.pending(owner_id)
    progress = screen.progress(owner_id)

    phase = 0 if not asked else (1 if waiting else 2)
    st.title("Your weekly check-in")
    stepper(phase)

    chosen = draw_sidebar(persona, asked, waiting, progress)
    if chosen != week_index:
        st.session_state["week_index"] = chosen
        st.rerun()

    if phase == 0:
        draw_log_form(svc, persona, checkin)
        return
    if phase == 1:
        draw_questions(svc, persona, checkin)
        return

    if pending:
        st.markdown("### Confirm what we understood")
        st.progress(progress.reviewed / max(1, progress.reviewed + progress.pending),
                    text=f"{progress.pending} left to confirm")
        with st.container(border=True):
            draw_card(screen, pending[0])
        if len(pending) > 1:
            st.caption(f"Next up: {', '.join(c.label for c in pending[1:])}")
        return

    if not checkin.finished_at:
        svc.finish_checkin(checkin)
        checkin.finished_at = svc.clock()
    report = build_report(svc, checkin)
    markdown = render_markdown(report)
    st.success("That is this week's check-in done. Nothing was saved that you did not "
               "confirm.")
    st.markdown(markdown)
    st.download_button("Download this report", markdown,
                       file_name=f"check-in-week-{report.week_index}.md",
                       mime="text/markdown")


main()
