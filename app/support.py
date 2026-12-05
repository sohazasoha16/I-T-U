"""Is a field backed by what the person actually said?

Plain text comparison, no LLM. The confirm screen uses it to flag a draft that goes
beyond the answer, and the service records the same judgement at draft time so the
weekly report can say how many of those the person changed.
"""
from __future__ import annotations

import re

from .models import Payload

# Fields that only name the thing. The person recognises these at a glance, and the
# wording rarely matches the answer word for word, so they are not coverage-checked.
IDENTITY_FIELDS = frozenset({"type", "system", "name", "name_or_role", "topic", "url"})

SUPPORT_THRESHOLD = 0.6
_STOPWORDS = frozenset({
    "the", "and", "for", "you", "your", "any", "are", "was", "were", "its", "that",
    "this", "with", "from", "not", "but", "all", "can", "has", "have", "will", "when",
})


def words(text: str) -> set[str]:
    return {w for w in re.findall("[a-z0-9]+", text.lower()) if len(w) >= 3}


def supported(value: str, answer: str, threshold: float = SUPPORT_THRESHOLD) -> bool:
    """Is this value mostly made of words the person actually used?"""
    need = words(value) - _STOPWORDS
    return not need or len(need & words(answer)) / len(need) >= threshold


def unsupported_fields(payload: Payload, answer_text: str) -> list[str]:
    """Fields the answer does not back up, in the order the screen shows them."""
    data = payload.model_dump(mode="json")
    return [name for name in payload.__class__.model_fields
            if name not in IDENTITY_FIELDS
            and data.get(name) is not None
            and not supported(str(data[name]), answer_text)]
