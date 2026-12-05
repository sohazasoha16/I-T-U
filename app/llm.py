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
    ExtractionRequest, ExtractionResponse, QuestionRequest, QuestionResponse,
)

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "data" / "fixtures"


class MissingFixture(KeyError):
    pass


def normalise(text: str) -> str:
    return " ".join(text.lower().split())


def cache_key(text: str) -> str:
    return hashlib.sha256(normalise(text).encode()).hexdigest()[:16]


class LLM(Protocol):
    def phrase_question(self, req: QuestionRequest) -> QuestionResponse: ...
    def extract(self, req: ExtractionRequest) -> ExtractionResponse: ...


_TEMPLATES = {
    "access": "Did you need access to {t} this week? Who approved it, and how did you ask?",
    "resource": "Did you use {t} this week? What is it for, and what catches people out?",
    "person": "Did you need to ask someone about {t}? Who, and how do you reach them?",
}


class FixtureLLM:
    """Deterministic stand-in for the model. Questions come from templates and
    extractions from data/fixtures/extractions.json (built by scripts/build_fixtures.py)."""

    def __init__(self, fixture_dir: Path = FIXTURE_DIR):
        path = fixture_dir / "extractions.json"
        self._extractions: dict[str, dict] = json.loads(path.read_text())

    def phrase_question(self, req: QuestionRequest) -> QuestionResponse:
        kind, _, rest = req.gap.topic_key.partition(".")
        topic = rest.replace("_", " ")
        return QuestionResponse(text=_TEMPLATES[kind].format(t=topic))

    def extract(self, req: ExtractionRequest) -> ExtractionResponse:
        key = cache_key(req.answer_text)
        if key not in self._extractions:
            raise MissingFixture(f"no fixture for answer {key}: {req.answer_text[:60]!r}")
        return ExtractionResponse.model_validate(self._extractions[key])
