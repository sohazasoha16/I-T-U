"""Step 3: gap finder, question picker, secret redaction.

Plain code decides the gaps, the question types and what counts as a secret.
The LLM only phrases the question text (here: offline templates).
"""
import json
import sys
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import models as m  # noqa: E402
from app.db import add_user, connect  # noqa: E402
from app.demo import run_week  # noqa: E402
from app.gaps import KEY_FIELDS, find_gaps, is_stale, load_checklist  # noqa: E402
from app.llm import FixtureLLM  # noqa: E402
from app.models import (  # noqa: E402
    AccessPayload, ExtractionResponse, Gap, GapReason, Item, ItemStatus, PersonPayload,
    ProcedurePayload, Question, QuestionType, ResourcePayload,
)
from app.questions import pick_followup, pick_questions, qtype_for, question_budget  # noqa: E402
from app.redaction import contains_secret, pointer_hint, scan  # noqa: E402
from app.service import CheckinService  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
USER = PERSONA["persona"]
WEEK1, WEEK2, WEEK3 = PERSONA["weeks"][0], PERSONA["weeks"][1], PERSONA["weeks"][2]
CHECKLIST = load_checklist(PERSONA)
SECRET_ANSWER = next(a["text"] for a in WEEK2["scripted_answers"] if "Winter2026!" in a["text"])
WEEK1_DATE = date.fromisoformat(WEEK1["date"])
WEEK3_DATE = date.fromisoformat(WEEK3["date"])


def svc_at(day: date = WEEK1_DATE) -> CheckinService:
    con = connect()
    add_user(con, USER["user_id"], USER["name"], USER["role"], PERSONA["department"])
    clock = lambda: datetime.combine(day, datetime.min.time().replace(hour=9))  # noqa: E731
    return CheckinService(con, FixtureLLM(), clock, checklist=CHECKLIST)


@pytest.fixture()
def svc():
    return svc_at()


def item(topic_key, payload, status=ItemStatus.confirmed, last_confirmed=WEEK1_DATE,
         review_after_days=90, item_id="itm_1"):
    return Item(
        id=item_id, owner_id=USER["user_id"], item_type=m.ItemType(payload.type),
        topic_key=topic_key, payload=payload, status=status,
        source_answer_id="ans_1", source_quote="q", created_at=datetime(2026, 7, 6, 9, 0),
        last_confirmed=last_confirmed, review_after_days=review_after_days,
    )


# ---------------------------------------------------------------- redaction

def test_persona_secret_is_redacted():
    result = scan(SECRET_ANSWER)
    assert result.findings
    for secret in PERSONA["secret_test_strings"]["must_redact"]:
        assert secret not in result.redacted_text
    assert "CI pipeline" in result.redacted_text  # the useful knowledge survives


def test_login_pair_is_reported_as_credentials():
    kinds = {f.kind for f in scan(SECRET_ANSWER).findings}
    assert kinds == {"credentials"}


def test_a_pointer_to_where_the_credential_lives_is_not_a_secret():
    for safe in PERSONA["secret_test_strings"]["must_not_redact"]:
        result = scan(safe)
        assert result.findings == [] and result.redacted_text == safe


def test_ordinary_answers_are_left_alone():
    for week in PERSONA["weeks"]:
        for ans in week["scripted_answers"]:
            if ans["text"] == SECRET_ANSWER:
                continue
            assert scan(ans["text"]).redacted_text == ans["text"]
            assert not contains_secret(ans["text"])


@pytest.mark.parametrize("text, secret, kind", [
    ("My password is Winter2026! so write it down.", "Winter2026!", "password"),
    ("pw: hunter2 for the kiosk", "hunter2", "password"),
    ("api_key = sk-abcd1234efgh5678ijkl", "sk-abcd1234efgh5678ijkl", "api_key"),
    ("token is ghp_abcd1234EFGH5678ijkl9012", "ghp_abcd1234EFGH5678ijkl9012", "token"),
    ("use AKIAIOSFODNN7EXAMPLE for uploads", "AKIAIOSFODNN7EXAMPLE", "aws_key"),
    ("Authorization: Bearer abcDEF123456ghiJKL789", "abcDEF123456ghiJKL789", "token"),
    ("the jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVPmB92K27u",
     "eyJhbGciOiJIUzI1NiJ9", "jwt"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj3\n-----END RSA PRIVATE KEY-----",
     "MIIBOgIBAAJBAKj3", "private_key"),
    ("the string 9f8e7d6c5b4a39281706a5b4c3d2e1f0abcdef12 is the deploy secret",
     "9f8e7d6c5b4a39281706a5b4c3d2e1f0abcdef12", "high_entropy"),
])
def test_known_secret_shapes_are_caught(text, secret, kind):
    result = scan(text)
    assert secret not in result.redacted_text
    assert kind in {f.kind for f in result.findings}


@pytest.mark.parametrize("text", [
    "The licence key sits in the IT licence portal, not with me.",
    "My password is stored in the company password vault.",
    "The password reset goes through the IT helpdesk.",
    "Ask the travel coordinator; booking closes Wednesday.",
])
def test_safe_sentences_are_not_false_positives(text):
    assert scan(text).redacted_text == text


def test_findings_point_at_spans_of_the_original_text():
    result = scan(SECRET_ANSWER)
    for f in result.findings:
        assert 0 <= f.start < f.end <= len(SECRET_ANSWER)
        assert "Winter2026!" in SECRET_ANSWER[f.start:f.end]
    starts = [f.start for f in result.findings]
    assert starts == sorted(starts)


def test_redaction_is_idempotent():
    once = scan(SECRET_ANSWER).redacted_text
    twice = scan(once)
    assert twice.findings == [] and twice.redacted_text == once


def test_pointer_hint_offers_a_pointer_instead_of_the_secret():
    hint = pointer_hint(scan(SECRET_ANSWER))
    assert hint and "vault" in hint.lower()
    assert pointer_hint(scan("Nothing secret here at all.")) is None


def test_answer_is_redacted_before_it_is_stored_or_sent_to_the_llm(svc):
    seen: list[str] = []
    inner = svc.llm

    class Spy:
        def phrase_question(self, req):
            return inner.phrase_question(req)

        def extract(self, req):
            seen.append(req.answer_text)
            return inner.extract(req)

    svc.llm = Spy()
    chk = svc.start_checkin(USER["user_id"], 2)
    q = svc.ask(chk, "resource.ci_pipeline", USER["role"])
    a, items = svc.answer(chk, q, SECRET_ANSWER, USER["role"])

    assert seen and "Winter2026!" not in seen[0]
    assert a.redacted is True and "Winter2026!" not in a.text
    stored = svc.con.execute("select text, redacted from answers where id=?", (a.id,)).fetchone()
    assert stored["redacted"] == 1 and "Winter2026!" not in stored["text"]
    assert items, "the real knowledge in the answer is still extracted"


def test_secret_never_reaches_the_database(svc):
    chk = svc.start_checkin(USER["user_id"], 2)
    q = svc.ask(chk, "resource.ci_pipeline", USER["role"])
    _, items = svc.answer(chk, q, SECRET_ANSWER, USER["role"])
    for it in items:
        svc.review(it.id, "approve")
    dump = "\n".join(svc.con.iterdump())
    assert "Winter2026!" not in dump


def test_redaction_is_audited(svc):
    chk = svc.start_checkin(USER["user_id"], 2)
    q = svc.ask(chk, "resource.ci_pipeline", USER["role"])
    svc.answer(chk, q, SECRET_ANSWER, USER["role"])
    actions = [r["action"] for r in svc.con.execute("select action from audit_log")]
    assert "redact_secret" in actions


def test_clean_answers_are_not_marked_redacted(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    s = WEEK1["scripted_answers"][0]
    q = svc.ask(chk, s["gap"], USER["role"])
    a, _ = svc.answer(chk, q, s["text"], USER["role"])
    assert a.redacted is False and a.text == s["text"]
    actions = [r["action"] for r in svc.con.execute("select action from audit_log")]
    assert "redact_secret" not in actions


def test_the_redacted_secret_answer_has_a_fixture():
    """Step 2 skipped it. Redaction happens first, so the redacted text is the fixture key."""
    resp = FixtureLLM().extract(m.ExtractionRequest(
        role=USER["role"], question_text="q", answer_text=scan(SECRET_ANSWER).redacted_text))
    assert resp.items and resp.items[0].topic_key == "resource.ci_pipeline"


# ---------------------------------------------------------------- gap finder

def test_checklist_loads_from_the_persona():
    assert len(CHECKLIST) == len(PERSONA["role_checklist"])
    assert {c.topic_key for c in CHECKLIST} == {c["topic_key"] for c in PERSONA["role_checklist"]}


def test_week_one_everything_is_missing():
    gaps = find_gaps([], CHECKLIST, WEEK1_DATE)
    assert len(gaps) == len(CHECKLIST)
    assert {g.reason for g in gaps} == {GapReason.missing}
    assert [g.priority for g in gaps] == sorted((g.priority for g in gaps), reverse=True)


def test_gaps_never_repeat_a_topic():
    gaps = find_gaps([], CHECKLIST, WEEK1_DATE)
    keys = [g.topic_key for g in gaps]
    assert len(keys) == len(set(keys))


def test_confirmed_item_closes_its_gap():
    items = [item("access.vpn",
                  AccessPayload(system="VPN access", who_grants="platform team"))]
    gaps = {g.topic_key: g for g in find_gaps(items, CHECKLIST, WEEK1_DATE)}
    assert "access.vpn" not in gaps


def test_unreviewed_draft_is_not_re_asked():
    items = [item("access.vpn", AccessPayload(system="VPN access"),
                  status=ItemStatus.draft, last_confirmed=None)]
    assert "access.vpn" not in {g.topic_key for g in find_gaps(items, CHECKLIST, WEEK1_DATE)}


def test_rejected_item_leaves_the_gap_open():
    items = [item("access.vpn", AccessPayload(system="VPN access"),
                  status=ItemStatus.rejected, last_confirmed=None)]
    gaps = {g.topic_key: g for g in find_gaps(items, CHECKLIST, WEEK1_DATE)}
    assert gaps["access.vpn"].reason is GapReason.missing


def test_confirmed_item_missing_a_key_field_is_vague():
    items = [item("access.vpn", AccessPayload(system="VPN access"))]
    gap = {g.topic_key: g for g in find_gaps(items, CHECKLIST, WEEK1_DATE)}["access.vpn"]
    assert gap.reason is GapReason.vague
    assert gap.missing_fields == ["who_grants"]
    assert set(gap.missing_fields) <= set(KEY_FIELDS["access"])


def test_key_fields_are_optional_fields_only():
    classes = {"access": AccessPayload, "resource": ResourcePayload,
               "person": PersonPayload, "procedure": ProcedurePayload}
    for kind, fields in KEY_FIELDS.items():
        for f in fields:
            assert f in classes[kind].model_fields
            assert not classes[kind].model_fields[f].is_required()


def test_staleness_uses_the_items_review_window():
    it = item("access.source_repo", AccessPayload(system="Code repository", who_grants="manager"),
              review_after_days=90)
    assert not is_stale(it, WEEK1_DATE)
    assert not is_stale(it, date(2026, 10, 4))   # day 90 exactly
    assert is_stale(it, date(2026, 10, 5))       # day 91
    assert is_stale(it, WEEK3_DATE)


def test_never_confirmed_item_is_not_stale():
    it = item("access.source_repo", AccessPayload(system="Code repository"),
              status=ItemStatus.draft, last_confirmed=None)
    assert not is_stale(it, WEEK3_DATE)


def test_stale_gap_wins_over_vague_for_the_same_topic():
    items = [item("access.vpn", AccessPayload(system="VPN access"))]  # also vague
    gap = {g.topic_key: g for g in find_gaps(items, CHECKLIST, date(2027, 7, 1))}["access.vpn"]
    assert gap.reason is GapReason.stale


def test_stale_outranks_missing_at_the_same_priority():
    items = [item("access.source_repo",
                  AccessPayload(system="Code repository", who_grants="platform lead"))]
    gaps = find_gaps(items, CHECKLIST, WEEK3_DATE)
    assert gaps[0].topic_key == "access.source_repo" and gaps[0].reason is GapReason.stale


def test_mentioned_topic_outside_the_checklist_is_a_new_gap():
    gaps = {g.topic_key: g for g in find_gaps(
        [], CHECKLIST, WEEK1_DATE, mentioned_topic_keys=["resource.team_wiki"])}
    assert gaps["resource.team_wiki"].reason is GapReason.new


def test_mentioned_topic_already_known_is_not_a_new_gap():
    items = [item("resource.deploy_runbook",
                  ResourcePayload(name="Deploy runbook", purpose="changes going to production"))]
    gaps = find_gaps(items, CHECKLIST, WEEK1_DATE,
                     mentioned_topic_keys=["resource.deploy_runbook"])
    assert "resource.deploy_runbook" not in {g.topic_key for g in gaps}


def test_after_week_one_only_the_untouched_topics_remain_missing(svc):
    run_week(svc, PERSONA, WEEK1, verbose=False)
    gaps = {g.topic_key: g.reason for g in svc.find_gaps(USER["user_id"], today=WEEK1_DATE)}
    asked = {a["gap"] for a in WEEK1["scripted_answers"]}
    assert not (asked & {k for k, r in gaps.items() if r is GapReason.missing})
    assert len([r for r in gaps.values() if r is GapReason.missing]) == len(CHECKLIST) - len(asked)


def test_week_three_sees_the_licence_item_as_stale(svc):
    run_week(svc, PERSONA, WEEK1, verbose=False)
    gaps = {g.topic_key: g for g in svc.find_gaps(USER["user_id"], today=WEEK3_DATE)}
    assert gaps["access.source_repo"].reason is GapReason.stale


# ---------------------------------------------------------------- question picker

def test_week_one_asks_five_questions():
    gaps = find_gaps([], CHECKLIST, WEEK1_DATE)
    assert len(pick_questions(gaps, week_index=1)) == 5


def test_later_weeks_ask_at_most_three():
    gaps = find_gaps([], CHECKLIST, WEEK1_DATE)
    for week in (2, 3, 4):
        assert len(pick_questions(gaps, week_index=week)) == 3


def test_budget_never_exceeds_the_number_of_gaps():
    assert question_budget(1, 2) == 2
    assert question_budget(4, 0) == 0


def test_questions_shrink_as_knowledge_builds():
    payloads = {
        "access": lambda: AccessPayload(system="s", who_grants="w"),
        "resource": lambda: ResourcePayload(name="n", purpose="p"),
        "person": lambda: PersonPayload(name_or_role="n", topic="t", how_to_reach="r"),
        "procedure": lambda: ProcedurePayload(name="n", steps=["a step"]),
    }
    counts = []
    known: list[Item] = []
    for take in (0, 5, len(CHECKLIST)):
        known = [item(c.topic_key, payloads[c.topic_key.split(".")[0]](), item_id=f"itm_{i}")
                 for i, c in enumerate(CHECKLIST[:take])]
        week = 1 if take == 0 else 2 + len(counts)
        counts.append(len(pick_questions(find_gaps(known, CHECKLIST, WEEK1_DATE), week_index=week)))
    assert counts == [5, 3, 0]
    assert counts[0] > counts[-1]


def test_picker_takes_the_highest_priority_gaps_first():
    gaps = find_gaps([], CHECKLIST, WEEK1_DATE)
    picked = pick_questions(gaps, week_index=1)
    assert [p.gap.priority for p in picked] == [5, 5, 5, 5, 4]
    assert min(p.gap.priority for p in picked) >= max(
        g.priority for g in gaps if g.topic_key not in {p.gap.topic_key for p in picked})


def test_picker_never_asks_the_same_topic_twice():
    g = Gap(topic_key="access.vpn", reason=GapReason.missing, priority=5)
    picked = pick_questions([g, g.model_copy()], week_index=1)
    assert len(picked) == 1


@pytest.mark.parametrize("gap, expected", [
    (Gap(topic_key="access.staging_env", reason=GapReason.missing, priority=3),
     QuestionType.who_where),
    (Gap(topic_key="resource.ci_pipeline", reason=GapReason.missing, priority=5),
     QuestionType.newcomer_trap),
    (Gap(topic_key="person.it_helpdesk", reason=GapReason.missing, priority=3),
     QuestionType.who_where),
    (Gap(topic_key="access.source_repo", reason=GapReason.stale, priority=5),
     QuestionType.teach_back),
    (Gap(topic_key="resource.team_wiki", reason=GapReason.new, priority=3),
     QuestionType.story),
    (Gap(topic_key="person.code_review", reason=GapReason.vague, priority=4,
         missing_fields=["how_to_reach"]), QuestionType.who_where),
    (Gap(topic_key="resource.incident_process", reason=GapReason.vague, priority=3,
         missing_fields=["known_catch"]), QuestionType.exception),
    (Gap(topic_key="resource.deploy_runbook", reason=GapReason.vague, priority=5,
         missing_fields=["purpose"]), QuestionType.story),
])
def test_question_type_follows_the_gap(gap, expected):
    assert qtype_for(gap) is expected


def test_every_planned_question_can_be_phrased_offline():
    llm = FixtureLLM()
    gaps = find_gaps([], CHECKLIST, WEEK1_DATE) + [
        Gap(topic_key="access.source_repo", reason=GapReason.stale, priority=5),
        Gap(topic_key="person.code_review", reason=GapReason.vague, priority=4,
            missing_fields=["how_to_reach"]),
    ]
    for p in pick_questions(gaps, week_index=1, max_questions=len(gaps)):
        text = llm.phrase_question(m.QuestionRequest(
            role=USER["role"], week_index=1, gap=p.gap, qtype=p.qtype)).text
        assert 10 < len(text) <= 240 and text.endswith("?")


def _extraction(score, needs_followup, hint=None):
    return ExtractionResponse(items=[], substance_score=score,
                              needs_followup=needs_followup, followup_hint=hint)


def question(is_followup=False):
    return Question(id="q_1", checkin_id="chk_1", qtype=QuestionType.who_where,
                    text="Who grants the site card?", target_topic_key="access.vpn",
                    gap_reason=GapReason.missing, is_followup=is_followup)


def test_followup_only_when_the_answer_was_thin():
    assert pick_followup(question(), _extraction(3, False)) is None
    assert pick_followup(question(), _extraction(1, False)) is not None
    assert pick_followup(question(), _extraction(3, True)) is not None


def test_only_one_followup_per_question():
    assert pick_followup(question(is_followup=True), _extraction(0, True)) is None


def test_followup_targets_the_same_topic_and_names_its_parent():
    f = pick_followup(question(), _extraction(1, True, "which person approves it"))
    assert f.is_followup and f.parent_question_id == "q_1"
    assert f.gap.topic_key == "access.vpn" and f.gap.reason is GapReason.vague
    assert f.qtype is QuestionType.who_where


def test_followup_about_a_missing_catch_asks_for_the_exception():
    f = pick_followup(question(), _extraction(1, True, "an example of when it goes wrong"))
    assert f.qtype is QuestionType.exception


# ---------------------------------------------------------------- service wiring

def test_plan_week_reads_the_database(svc):
    planned = svc.plan_week(USER["user_id"], week_index=1, today=WEEK1_DATE)
    assert len(planned) == 5
    run_week(svc, PERSONA, WEEK1, verbose=False)
    again = svc.plan_week(USER["user_id"], week_index=2, today=WEEK1_DATE)
    assert len(again) <= 3
    asked = {a["gap"] for a in WEEK1["scripted_answers"]}
    assert not ({p.gap.topic_key for p in again if p.gap.reason is GapReason.missing} & asked)


def test_ask_planned_records_the_gap_and_the_type(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    planned = svc.plan_week(USER["user_id"], week_index=1, today=WEEK1_DATE)[0]
    q = svc.ask_planned(chk, planned, USER["role"])
    row = svc.con.execute("select * from questions where id=?", (q.id,)).fetchone()
    assert row["target_topic_key"] == planned.gap.topic_key
    assert row["gap_reason"] == planned.gap.reason.value
    assert row["qtype"] == planned.qtype.value
    assert row["is_followup"] == 0 and row["parent_question_id"] is None


def test_followup_question_is_stored_as_a_child(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    parent = svc.ask(chk, "access.vpn", USER["role"])
    follow = pick_followup(parent, _extraction(1, True, "who approves it"))
    child = svc.ask_planned(chk, follow, USER["role"])
    row = svc.con.execute("select * from questions where id=?", (child.id,)).fetchone()
    assert row["is_followup"] == 1 and row["parent_question_id"] == parent.id
    assert svc.con.execute("select n_questions from checkins where id=?",
                           (chk.id,)).fetchone()[0] == 2


def test_items_carry_the_review_window_from_the_checklist(svc):
    chk = svc.start_checkin(USER["user_id"], 1)
    s = next(a for a in WEEK1["scripted_answers"] if a["gap"] == "access.vpn")
    q = svc.ask(chk, s["gap"], USER["role"])
    _, items = svc.answer(chk, q, s["text"], USER["role"])
    expected = next(c for c in CHECKLIST if c.topic_key == "access.vpn").review_after_days
    assert items[0].review_after_days == expected == 180


def test_gap_and_planned_question_schemas_export():
    out = ROOT / "data" / "schemas"
    out.mkdir(exist_ok=True)
    for name in ["Gap", "PlannedQuestion", "ChecklistEntry"]:
        schema = getattr(m, name).model_json_schema()
        assert schema["type"] == "object"
        (out / f"{name}.schema.json").write_text(json.dumps(schema, indent=2))
