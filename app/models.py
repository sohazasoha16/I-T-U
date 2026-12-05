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
    procedure = "procedure"   # a pipeline of actions: how a job is actually done here


class ItemStatus(str, Enum):
    draft = "draft"          # proposed by AI, not yet reviewed
    confirmed = "confirmed"  # approved or edited by the person
    rejected = "rejected"    # person rejected it
    stale = "stale"          # confirmed once, past its review window
    superseded = "superseded"  # replaced by a newer pipeline the person confirmed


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


class AnswerOutcome(str, Enum):
    """What picking an option means. Plain code acts on this, not the label."""
    reconfirm = "reconfirm"  # nothing changed: stamp what is already known, no typing
    detail = "detail"        # we need the person's words; the comment is the answer
    skip = "skip"            # did not come up, or they do not know yet
    replace = "replace"      # the new pipeline becomes the recorded one
    exception = "exception"  # a one-off: keep the old pipeline, note the exception


class GapReason(str, Enum):
    missing = "missing"    # nothing known for this topic
    new = "new"            # person mentioned something we have no item for
    stale = "stale"        # confirmed item past its review window
    vague = "vague"        # item exists but key fields are empty
    repeat = "repeat"      # they did something we already hold a procedure for


# ---------- answer options (the person picks instead of typing) ----------

class AnswerOption(BaseModel):
    """One button under a question. Code decides the set; the labels are fixed, so a
    repeat question can be answered in one click."""
    key: str
    label: str
    outcome: AnswerOutcome
    comment_prompt: str = Field(
        ..., description="What the comment box asks for under this option."
    )
    comment_required: bool = False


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


class ProcedurePayload(BaseModel):
    """How a job is actually done here: the pipeline of actions, in order."""
    type: Literal["procedure"] = "procedure"
    name: str
    steps: list[str] = Field(default_factory=list, description="The pipeline, in order.")
    when_to_use: Optional[str] = None
    known_catch: Optional[str] = None


class PersonPayload(BaseModel):
    type: Literal["person"] = "person"
    name_or_role: str
    topic: str
    how_to_reach: Optional[str] = None
    best_time: Optional[str] = None


Payload = Union[AccessPayload, ResourcePayload, PersonPayload, ProcedurePayload]


# ---------- stored entities ----------

class Item(BaseModel):
    id: str
    department: str = "digital_engineering"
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
    unsupported_at_draft: bool = Field(
        False,
        description="The model wrote a field the person's answer did not back up."
    )
    created_at: datetime
    last_confirmed: Optional[date] = None
    review_after_days: int = 90
    replaces: Optional[str] = Field(
        None, description="Item this one supersedes once the person confirms it."
    )
    exception_to: Optional[str] = Field(
        None, description="Item this is a one-off exception to; that item stays as it is."
    )


class Answer(BaseModel):
    id: str
    checkin_id: str
    question_id: str
    text: str
    option_key: Optional[str] = Field(
        None, description="The option the person picked, if they picked one."
    )
    redacted: bool = False
    substance_score: int = Field(0, ge=0, le=4)  # specific, example, exception, names/places


class Question(BaseModel):
    id: str
    checkin_id: str
    entry_id: Optional[str] = Field(
        None, description="The line of the person's own log this question is about."
    )
    qtype: QuestionType
    text: str
    target_topic_key: Optional[str] = None
    gap_reason: Optional[GapReason] = None
    is_followup: bool = False
    parent_question_id: Optional[str] = None
    options: list[AnswerOption] = Field(
        default_factory=list, description="What the person can pick instead of typing."
    )
    allow_free_text: bool = True


class Checkin(BaseModel):
    id: str
    owner_id: str
    week_index: int
    started_at: datetime
    finished_at: Optional[datetime] = None
    n_questions: int = 0


class Response(BaseModel):
    """What came of one answer: what was stored, what was drafted, what was re-confirmed."""
    answer: Answer
    option_key: Optional[str] = None
    outcome: AnswerOutcome
    items: list[Item] = []
    reconfirmed: list[Item] = []


class ReviewEvent(BaseModel):
    """One approve/edit/reject decision. Feeds the review-quality metric."""
    id: str
    item_id: str
    action: Literal["approve", "edit", "reject"]
    changed_fields: list[str] = []
    seconds_on_item: Optional[float] = None
    was_flagged: bool = False  # the draft had an unsupported field when it was shown
    at: datetime


class AuditEvent(BaseModel):
    id: str
    at: datetime
    actor_id: str
    action: str
    target_type: str
    target_id: str
    detail: Optional[str] = None


# ---------- gap finder and question picker (plain code) contracts ----------

class ChecklistEntry(BaseModel):
    """One thing a person in this role is expected to know. The gap finder works
    through this list; it is role data, not something the LLM decides."""
    topic_key: str
    label: str
    priority: int = Field(3, ge=1, le=5)
    review_after_days: int = 90


class Gap(BaseModel):
    topic_key: str
    reason: GapReason
    priority: int = Field(..., ge=1, le=5)
    note: Optional[str] = None
    missing_fields: list[str] = Field(
        default_factory=list,
        description="Key fields still empty on a confirmed item (reason='vague').",
    )


class PlannedQuestion(BaseModel):
    """A gap plus the question type code chose for it. The LLM only phrases the text."""
    gap: Gap
    qtype: QuestionType
    is_followup: bool = False
    parent_question_id: Optional[str] = None
    entry_id: Optional[str] = None
    entry_text: Optional[str] = None
    allow_free_text: bool = True
    options: Optional[list["AnswerOption"]] = Field(
        None, description="Set when code picks the options itself; otherwise options_for()."
    )


# ---------- confirm screen (what the person reviews) ----------

class DraftField(BaseModel):
    """One payload field as the confirm screen shows it."""
    name: str
    value: Optional[str] = None
    is_empty: bool = False
    is_key_field: bool = False
    is_list: bool = Field(
        False, description="A list field (steps): shown and edited one line per entry."
    )
    unsupported: bool = Field(
        False, description="The answer does not back this value up. Read it again before approving."
    )


class DraftCard(BaseModel):
    """A draft plus everything the person needs to judge it: the question they were
    asked, their own words, and what the AI made of them."""
    item_id: str
    topic_key: str
    label: str
    item_type: ItemType
    status: ItemStatus
    fields: list[DraftField]
    editable_fields: list[str]
    question_text: str
    source_quote: str
    answer_text: str
    answer_redacted: bool = False
    redaction_note: Optional[str] = None
    unsupported_fields: list[str] = []
    key_fields_missing: list[str] = []


class ReviewProgress(BaseModel):
    pending: int = 0
    confirmed: int = 0
    rejected: int = 0
    edited: int = 0
    reviewed: int = 0
    done: bool = False


# ---------- the person's own weekly log ----------

class WorkLogEntry(BaseModel):
    """One bullet point: something the person did this week, in their words."""
    id: str
    text: str


class EntryKind(str, Enum):
    new = "new"        # nothing recorded matches this line
    repeat = "repeat"  # we already hold a procedure for it


class EntryMatch(BaseModel):
    """What plain code made of one line of the log."""
    entry: WorkLogEntry
    kind: EntryKind
    item_id: Optional[str] = None
    topic_key: Optional[str] = None
    subject: Optional[str] = None   # what we already call it
    score: float = 0.0


# ---------- weekly report and measurement ----------

class ReportLine(BaseModel):
    topic_key: str
    label: str
    change: Literal["added", "edited", "dropped", "reconfirmed", "replaced", "one_off"]
    summary: str
    item_id: str


class OpenItem(BaseModel):
    """Something the guide still needs, and why it is still needed."""
    topic_key: str
    label: str
    reason: GapReason
    detail: str


class Coverage(BaseModel):
    covered: int
    total: int

    @property
    def fraction(self) -> float:
        return self.covered / self.total if self.total else 0.0


class ReviewQuality(BaseModel):
    """What the person actually did with the drafts, counted from review events.

    `flagged` is the drafts where the model wrote something the answer did not back up.
    `flagged_changed` is how many of those the person edited or rejected - the closest
    honest measure of whether review is real, with nothing staged.
    """
    reviewed: int = 0
    approved: int = 0
    edited: int = 0
    rejected: int = 0
    flagged: int = 0
    flagged_changed: int = 0

    @property
    def changed(self) -> int:
        return self.edited + self.rejected

    @property
    def flagged_catch_rate(self) -> Optional[float]:
        return self.flagged_changed / self.flagged if self.flagged else None


class WeeklyReport(BaseModel):
    owner_id: str
    owner_name: str
    week_index: int
    week_of: date
    questions_asked: int = 0
    questions_answered: int = 0
    answered_in_one_click: int = 0
    followups: int = 0
    added: list[ReportLine] = []
    edited: list[ReportLine] = []
    dropped: list[ReportLine] = []
    reconfirmed: list[ReportLine] = []
    replaced: list[ReportLine] = []   # a new pipeline took over from an old one
    one_offs: list[ReportLine] = []   # kept beside a procedure, not instead of it
    waiting_to_confirm: int = 0
    notes: list[str] = []
    still_open: list[OpenItem] = []
    coverage: Coverage = Coverage(covered=0, total=0)
    review: ReviewQuality = ReviewQuality()
    flagged_labels: list[str] = []


# ---------- LLM contracts ----------

class QuestionRequest(BaseModel):
    """Input to the question-phrasing call. The gap and type are chosen by code."""
    role: str
    week_index: int
    gap: Gap
    qtype: QuestionType
    entry_text: Optional[str] = Field(
        None, description="The line the person wrote, when the question is about their log."
    )
    subject: Optional[str] = Field(
        None, description="What we already call this thing, for a repeat question."
    )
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
