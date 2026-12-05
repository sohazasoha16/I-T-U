"""LLM interface and the offline fixture implementation.

Every LLM call goes through the LLM protocol, so tests and the demo run from
fixtures with no network. A real model client can be added later behind the
same two methods. Fixtures are keyed by a hash of the normalised input text,
which is also how a real client's cache will be keyed.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Protocol

from .models import (
    ExtractionRequest, ExtractionResponse, GapReason, QuestionRequest, QuestionResponse,
    QuestionType,
)

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "data" / "fixtures"


class MissingFixture(KeyError):
    pass


def normalise(text: str) -> str:
    return " ".join(text.lower().split())


def cache_key(text: str) -> str:
    return hashlib.sha256(normalise(text).encode()).hexdigest()[:16]


def _shorten(text: str, limit: int = 120) -> str:
    """Keep a quoted line short enough to leave room for the question itself."""
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "..."


class LLM(Protocol):
    def phrase_question(self, req: QuestionRequest) -> QuestionResponse: ...
    def extract(self, req: ExtractionRequest) -> ExtractionResponse: ...


_TEMPLATES = {
    "access": "Did you need access to {t} this week? Who approved it, and how did you ask?",
    "resource": "Did you use {t} this week? What is it for, and what catches people out?",
    "person": "Did you need to ask someone about {t}? Who, and how do you reach them?",
}
_FALLBACK = "Can you say how {t} works here, in your own words?"

# Questions about a line of the person's own log. The line is quoted back so they can
# see exactly what is being asked about.
_LOG_NEW = 'You wrote: "{q}" That is new here - how did you do it, step by step?'
_LOG_REPEAT = 'You wrote: "{q}" You have done this before - how was it done this time?'
_LOG_DECISION = ('Should that become how we do "{s}" from now on, or was it a one-off?')

# A stale or thin item is re-asked differently: confirm it rather than start again.
_REASON_TEMPLATES = {
    "stale": "You mentioned {t} before. How did it go this time?",
    "vague": "One more on {t}: who do you go to, and how do you reach them?",
    "new": "You mentioned {t}. What is it, and when would a new person need it?",
}


class FixtureLLM:
    """Deterministic stand-in for the model. Questions come from templates and
    extractions from data/fixtures/extractions.json (built by scripts/build_fixtures.py)."""

    def __init__(self, fixture_dir: Path = FIXTURE_DIR):
        path = fixture_dir / "extractions.json"
        self._extractions: dict[str, dict] = json.loads(path.read_text())

    def phrase_question(self, req: QuestionRequest) -> QuestionResponse:
        kind, _, rest = req.gap.topic_key.partition(".")
        topic = (rest or kind).replace("_", " ")
        reason = req.gap.reason.value if req.gap.reason else None
        if req.qtype is QuestionType.counterfactual and req.gap.reason is GapReason.repeat:
            return QuestionResponse(
                text=_LOG_DECISION.format(s=req.subject or topic))
        if req.entry_text:
            quote = _shorten(req.entry_text)
            template = _LOG_REPEAT if reason == "repeat" else _LOG_NEW
            return QuestionResponse(text=template.format(q=quote))
        template = _REASON_TEMPLATES.get(reason) or _TEMPLATES.get(kind, _FALLBACK)
        return QuestionResponse(text=template.format(t=topic))

    def extract(self, req: ExtractionRequest) -> ExtractionResponse:
        key = cache_key(req.answer_text)
        if key not in self._extractions:
            raise MissingFixture(f"no fixture for answer {key}: {req.answer_text[:60]!r}")
        return ExtractionResponse.model_validate(self._extractions[key])
