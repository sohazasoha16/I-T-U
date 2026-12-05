"""The question picker. Plain code chooses which gaps to ask and in what style.

The question playbook: story, exception, who/where, newcomer trap, hidden rule,
counterfactual, teach-back. Code picks the type from the gap; the LLM only writes
the sentence. Questions get fewer as knowledge builds, because gaps get fewer and
the weekly budget drops after the first week.
"""
from __future__ import annotations

from typing import Iterable, Optional, Sequence

from .gaps import sort_gaps
from .models import (
    AnswerOption, AnswerOutcome, EntryKind, EntryMatch, ExtractionResponse, Gap, GapReason,
    PlannedQuestion, Question, QuestionType,
)

FIRST_WEEK_BUDGET = 5
LATER_WEEK_BUDGET = 3
MIN_SUBSTANCE = 2  # 0-4: specific, example, exception, names/places

_MISSING_QTYPE = {
    "access": QuestionType.who_where,
    "resource": QuestionType.newcomer_trap,
    "person": QuestionType.who_where,
}

_VAGUE_QTYPE = {
    "who_grants": QuestionType.who_where,
    "how_to_request": QuestionType.who_where,
    "how_to_reach": QuestionType.who_where,
    "best_time": QuestionType.who_where,
    "known_catch": QuestionType.exception,
    "purpose": QuestionType.story,
    "when_to_use": QuestionType.story,
    "credential_pointer": QuestionType.hidden_rule,
}

_WHO_WORDS = ("who", "name", "person", "role", "contact", "reach", "approve", "grants")

# Most weeks the answer is "same as last time". Typing that out again is the manual work
# this tool exists to remove, so a question about something we already know offers it as
# one click. Everything else asks for the person's own words.
REPEAT_OPTIONS: list[AnswerOption] = [
    AnswerOption(key="same", label="Same as usual", outcome=AnswerOutcome.reconfirm,
                 comment_prompt="Anything worth adding? (optional)"),
    AnswerOption(key="almost", label="Almost the same, something was different",
                 outcome=AnswerOutcome.detail, comment_required=True,
                 comment_prompt="What was different this time?"),
    AnswerOption(key="different", label="Completely different this time",
                 outcome=AnswerOutcome.detail, comment_required=True,
                 comment_prompt="How did it work this time?"),
    AnswerOption(key="asked", label="I asked someone", outcome=AnswerOutcome.detail,
                 comment_required=True,
                 comment_prompt="Who did you ask, and how do you reach them?"),
    AnswerOption(key="not_this_week", label="It did not come up this week",
                 outcome=AnswerOutcome.skip,
                 comment_prompt="Anything worth adding? (optional)"),
]

# Nothing is known yet, so the person's words are the point. The options are escape
# hatches, so an unanswerable question costs one click instead of a blank box.
FIRST_TIME_OPTIONS: list[AnswerOption] = [
    AnswerOption(key="asked", label="I asked someone", outcome=AnswerOutcome.detail,
                 comment_required=True,
                 comment_prompt="Who did you ask, and how do you reach them?"),
    AnswerOption(key="not_yet", label="Has not come up yet", outcome=AnswerOutcome.skip,
                 comment_prompt="Anything worth adding? (optional)"),
    AnswerOption(key="dont_know", label="I do not know yet", outcome=AnswerOutcome.skip,
                 comment_prompt="Who might know? (optional)"),
]


# Asked about a line of the person's own log that repeats something we already hold.
# "As usual" is the common case and costs one click.
WORK_REPEAT_OPTIONS: list[AnswerOption] = [
    AnswerOption(key="as_usual", label="The usual way", outcome=AnswerOutcome.reconfirm,
                 comment_prompt="Anything worth adding? (optional)"),
    AnswerOption(key="almost", label="Almost the same, one thing was different",
                 outcome=AnswerOutcome.detail, comment_required=True,
                 comment_prompt="What was different this time?"),
    AnswerOption(key="new_way", label="A completely new way",
                 outcome=AnswerOutcome.detail, comment_required=True,
                 comment_prompt="Describe the new way, step by step."),
    AnswerOption(key="skip", label="Skip this one", outcome=AnswerOutcome.skip,
                 comment_prompt="Anything worth adding? (optional)"),
]

# Asked about a line we hold nothing for. His words are the point, so the box leads.
WORK_NEW_OPTIONS: list[AnswerOption] = [
    AnswerOption(key="asked", label="Someone walked me through it",
                 outcome=AnswerOutcome.detail, comment_required=True,
                 comment_prompt="Who, and what did they tell you to do?"),
    AnswerOption(key="not_worth_it", label="Too small to write down",
                 outcome=AnswerOutcome.skip,
                 comment_prompt="Anything worth adding? (optional)"),
    AnswerOption(key="skip", label="Skip this one", outcome=AnswerOutcome.skip,
                 comment_prompt="Anything worth adding? (optional)"),
]

# The one question that decides what the guide keeps. Only asked when something changed.
DECISION_OPTIONS: list[AnswerOption] = [
    AnswerOption(key="replace", label="Yes - this is how it works now",
                 outcome=AnswerOutcome.replace,
                 comment_prompt="Anything worth adding? (optional)"),
    AnswerOption(key="exception", label="No - that was a one-off",
                 outcome=AnswerOutcome.exception,
                 comment_prompt="What made this time different? (optional)"),
]

CHANGED_SOMETHING = ("almost", "new_way", "different")


def plan_from_matches(matches: Iterable[EntryMatch]) -> list[PlannedQuestion]:
    """One question per line of the log, in the order the person wrote it."""
    planned = []
    for match in matches:
        repeat = match.kind is EntryKind.repeat
        gap = Gap(
            topic_key=match.topic_key or f"log.{match.entry.id}",
            reason=GapReason.repeat if repeat else GapReason.new,
            priority=3, note=match.subject,
        )
        planned.append(PlannedQuestion(
            gap=gap, qtype=QuestionType.teach_back if repeat else QuestionType.story,
            entry_id=match.entry.id, entry_text=match.entry.text,
            options=[o.model_copy(deep=True)
                     for o in (WORK_REPEAT_OPTIONS if repeat else WORK_NEW_OPTIONS)],
        ))
    return planned


def decision_for(question: Question, subject: Optional[str] = None) -> PlannedQuestion:
    """The replace-or-exception question. Code only asks it when something changed."""
    return PlannedQuestion(
        gap=Gap(topic_key=question.target_topic_key or "unknown", reason=GapReason.repeat,
                priority=3, note=subject),
        qtype=QuestionType.counterfactual, is_followup=True,
        parent_question_id=question.id, entry_id=question.entry_id,
        allow_free_text=False,   # it is a decision, not an essay
        options=[o.model_copy(deep=True) for o in DECISION_OPTIONS],
    )


def options_for(target) -> list[AnswerOption]:
    """The options under a question. Code decides them from the gap, not the model.

    Something already recorded can be compared with ("same as usual"); a first-time
    question cannot, so it only gets the escape hatches. A follow-up is always chasing
    one missing detail, so it is treated as a first-time question.
    """
    gap = target
    if isinstance(target, PlannedQuestion):
        if target.is_followup:
            return [o.model_copy(deep=True) for o in FIRST_TIME_OPTIONS]
        gap = target.gap
    if gap.reason is GapReason.repeat:
        return [o.model_copy(deep=True) for o in WORK_REPEAT_OPTIONS]
    base = (REPEAT_OPTIONS if gap.reason in (GapReason.stale, GapReason.vague)
            else FIRST_TIME_OPTIONS)
    return [o.model_copy(deep=True) for o in base]


def question_budget(week_index: int, n_gaps: int) -> int:
    """3-5 questions a week, never more than there are gaps."""
    cap = FIRST_WEEK_BUDGET if week_index <= 1 else LATER_WEEK_BUDGET
    return max(0, min(cap, n_gaps))


def qtype_for(gap: Gap) -> QuestionType:
    if gap.reason in (GapReason.stale, GapReason.repeat):
        return QuestionType.teach_back      # "is this still how it works?"
    if gap.reason is GapReason.new:
        return QuestionType.story
    if gap.reason is GapReason.vague:
        for field in gap.missing_fields:
            if field in _VAGUE_QTYPE:
                return _VAGUE_QTYPE[field]
        return QuestionType.exception
    kind = gap.topic_key.split(".")[0]
    return _MISSING_QTYPE.get(kind, QuestionType.who_where)


def pick_questions(gaps: Iterable[Gap], week_index: int,
                   max_questions: Optional[int] = None) -> list[PlannedQuestion]:
    """The week's questions: highest priority gaps first, one per topic, within budget."""
    ordered = sort_gaps(gaps)
    budget = (max_questions if max_questions is not None
              else question_budget(week_index, len(ordered)))
    picked: list[PlannedQuestion] = []
    seen: set[str] = set()
    for gap in ordered:
        if len(picked) >= budget:
            break
        if gap.topic_key in seen:
            continue
        seen.add(gap.topic_key)
        picked.append(PlannedQuestion(gap=gap, qtype=qtype_for(gap)))
    return picked


def needs_followup(extraction: ExtractionResponse) -> bool:
    return extraction.needs_followup or extraction.substance_score < MIN_SUBSTANCE


def pick_followup(question: Question, extraction: ExtractionResponse,
                  gap: Optional[Gap] = None) -> Optional[PlannedQuestion]:
    """One follow-up at most, and only when the answer was thin.

    Asking twice about the same thin answer is the kind of nagging that makes people
    rubber-stamp, so a follow-up never gets a follow-up.
    """
    if question.is_followup or not needs_followup(extraction):
        return None
    hint = (extraction.followup_hint or "").lower()
    qtype = (QuestionType.who_where if any(w in hint for w in _WHO_WORDS)
             else QuestionType.exception)
    if gap is None:
        gap = Gap(topic_key=question.target_topic_key or "unknown",
                  reason=GapReason.vague, priority=3, note=extraction.followup_hint)
    return PlannedQuestion(gap=gap, qtype=qtype, is_followup=True,
                           parent_question_id=question.id)


def plan_from_gaps(gaps: Sequence[Gap], week_index: int) -> list[PlannedQuestion]:
    """Convenience wrapper used by the service and the demo."""
    return pick_questions(gaps, week_index)
