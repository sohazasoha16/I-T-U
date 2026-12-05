"""Data model and LLM contracts for the weekly knowledge check-in.

These Pydantic models are the single source of truth. The database schema,
the LLM structured-output schemas and the front-end types all derive from them.
Rule: the LLM only produces language (question text, extracted drafts).
Gaps, staleness and permissions are decided by plain code.
"""
from __future__ import annotations

from datetime import date, datetime
from enum import Enum
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field


# ---------- enums ----------

class ItemType(str, Enum):
    access = "access"
    resource = "resource"
    person = "person"


class ItemStatus(str, Enum):
    draft = "draft"          # proposed by AI, not yet reviewed
    confirmed = "confirmed"  # approved or edited by the person
    rejected = "rejected"    # person rejected it
    stale = "stale"          # confirmed once, past its review window


class Visibility(str, Enum):
    private = "private"
    team = "team"
    successor = "successor"


class QuestionType(str, Enum):
    story = "story"
    exception = "exception"
    who_where = "who_where"
    newcomer_trap = "newcomer_trap"
    hidden_rule = "hidden_rule"
    counterfactual = "counterfactual"
    teach_back = "teach_back"


class GapReason(str, Enum):
    missing = "missing"    # nothing known for this topic
    new = "new"            # person mentioned something we have no item for
    stale = "stale"        # confirmed item past its review window
    vague = "vague"        # item exists but key fields are empty


# ---------- item payloads (one per item type) ----------

class AccessPayload(BaseModel):
    type: Literal["access"] = "access"
    system: str
    who_grants: Optional[str] = None
    how_to_request: Optional[str] = None
    typical_wait: Optional[str] = None
    renewal_date: Optional[date] = None
    renewal_note: Optional[str] = Field(None, description="Free text such as 'each July'.")
    credential_pointer: Optional[str] = Field(
        None, description="WHERE the credential lives, never the secret itself."
    )


class ResourcePayload(BaseModel):
    type: Literal["resource"] = "resource"
    name: str
    url: Optional[str] = None
    purpose: Optional[str] = None
    when_to_use: Optional[str] = None
    known_catch: Optional[str] = None


class PersonPayload(BaseModel):
    type: Literal["person"] = "person"
    name_or_role: str
    topic: str
    how_to_reach: Optional[str] = None
    best_time: Optional[str] = None


Payload = Union[AccessPayload, ResourcePayload, PersonPayload]


# ---------- stored entities ----------

class Item(BaseModel):
    id: str
    department: str = "mining_ops"
    owner_id: str
    item_type: ItemType
    topic_key: str = Field(
        ..., description="Stable key used by the gap finder, e.g. 'access.planning_software'."
    )
    payload: Payload = Field(..., discriminator="type")
    status: ItemStatus = ItemStatus.draft
    visibility: Visibility = Visibility.private
    source_answer_id: str
    source_quote: str = Field(..., description="Exact sentence(s) the item was drawn from.")
    is_planted_wrong: bool = Field(
        False, description="True for deliberately wrong drafts used to test review quality."
    )
    created_at: datetime
    last_confirmed: Optional[date] = None
    review_after_days: int = 90


class Answer(BaseModel):
    id: str
    checkin_id: str
    question_id: str
    text: str
    redacted: bool = False
    substance_score: int = Field(0, ge=0, le=4)  # specific, example, exception, names/places


class Question(BaseModel):
    id: str
    checkin_id: str
    qtype: QuestionType
    text: str
    target_topic_key: Optional[str] = None
    gap_reason: Optional[GapReason] = None
    is_followup: bool = False
    parent_question_id: Optional[str] = None


class Checkin(BaseModel):
    id: str
    owner_id: str
    week_index: int
    started_at: datetime
    finished_at: Optional[datetime] = None
    n_questions: int = 0


class ReviewEvent(BaseModel):
    """One approve/edit/reject decision. Feeds the review-quality metric."""
    id: str
    item_id: str
    action: Literal["approve", "edit", "reject"]
    changed_fields: list[str] = []
    seconds_on_item: Optional[float] = None
    was_planted_wrong: bool = False
    at: datetime


class AuditEvent(BaseModel):
    id: str
    at: datetime
    actor_id: str
    action: str
    target_type: str
    target_id: str
    detail: Optional[str] = None


# ---------- gap finder (plain code) contract ----------

class Gap(BaseModel):
    topic_key: str
    reason: GapReason
    priority: int = Field(..., ge=1, le=5)
    note: Optional[str] = None


# ---------- LLM contracts ----------

class QuestionRequest(BaseModel):
    """Input to the question-phrasing call. The gap and type are chosen by code."""
    role: str
    week_index: int
    gap: Gap
    qtype: QuestionType
    recent_context: list[str] = Field(
        default_factory=list, description="Short facts from this week's earlier answers."
    )


class QuestionResponse(BaseModel):
    text: str = Field(..., max_length=240, description="One short, specific question.")


class DraftItem(BaseModel):
    topic_key: str
    payload: Payload = Field(..., discriminator="type")
    source_quote: str = Field(..., description="Verbatim from the answer.")
    confidence: Literal["high", "medium", "low"]
    missing_fields: list[str] = []


class ExtractionRequest(BaseModel):
    role: str
    question_text: str
    answer_text: str  # already passed through secret redaction
    known_topic_keys: list[str] = []


class ExtractionResponse(BaseModel):
    items: list[DraftItem]
    substance_score: int = Field(..., ge=0, le=4)
    needs_followup: bool
    followup_hint: Optional[str] = Field(
        None, description="What concrete detail is missing (name, link, example)."
    )


class SecretFinding(BaseModel):
    kind: str
    start: int
    end: int


class SecretScanResult(BaseModel):
    redacted_text: str
    findings: list[SecretFinding]


class KBQuestion(BaseModel):
    asker_id: str
    text: str


class KBAnswer(BaseModel):
    answer: Optional[str] = None
    cited_item_ids: list[str] = []
    status: Literal["answered", "dont_know"]
    route_to: Optional[str] = Field(
        None, description="Person to ask when status is dont_know."
    )
