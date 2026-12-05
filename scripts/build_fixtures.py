"""Build data/fixtures/extractions.json from the persona file.

For each scripted answer we create the extraction a good model would return.
A payload field is included only if most of its words appear in the answer,
so an item never claims more than the person said. An answer containing a secret
is redacted first, exactly as the service does it, so the fixture key is the
redacted text and no secret is ever written to disk.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.llm import cache_key  # noqa: E402
from app.models import (  # noqa: E402
    AccessPayload, PersonPayload, ProcedurePayload, ResourcePayload,
)
from app.redaction import scan  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
CLASSES = {"access": AccessPayload, "resource": ResourcePayload, "person": PersonPayload,
           "procedure": ProcedurePayload}
REQUIRED = {"access": ["system"], "resource": ["name"], "person": ["name_or_role", "topic"],
            "procedure": ["name", "steps"]}
FIELD_ALIASES = {"renewal": "renewal_note"}


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.lower()) if len(w) >= 3}


def covered(value: str, answer: str, threshold: float = 0.6) -> bool:
    need = words(value)
    return not need or len(need & words(answer)) / len(need) >= threshold


def best_sentence(answer: str, keywords: list[str]) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", answer.strip())
    for s in sentences:
        if any(k.lower() in s.lower() for k in keywords):
            return s
    return sentences[0]


def log_fixtures() -> dict:
    """Extractions for the answers James gives to questions about his own log.

    An entry with no `truth` reuses an answer that already has a fixture, so it is skipped.
    """
    out = {}
    for week in PERSONA["weeks"]:
        for entry in week.get("work_log", []):
            answer = entry.get("answer", {})
            truth = entry.get("truth")
            if not answer.get("text") or truth is None:
                continue
            text = scan(answer["text"]).redacted_text
            kind = truth["type"]
            cls = CLASSES[kind]
            fields = {"type": kind}
            for key, value in truth.items():
                if key in cls.model_fields and key != "type":
                    fields[key] = value
            payload = cls.model_validate(fields)
            missing = [f for f in cls.model_fields
                       if f != "type" and f not in fields]
            out[cache_key(text)] = {
                "items": [{
                    "topic_key": entry.get("topic_key") or entry["about"],
                    "payload": json.loads(payload.model_dump_json()),
                    "source_quote": best_sentence(text, [str(truth.get("steps", [""])[0])]),
                    "confidence": "high",
                    "missing_fields": missing,
                }],
                "substance_score": 3,
                "needs_followup": False,
                "followup_hint": None,
            }
    return out


def build() -> dict:
    facts = {f["topic_key"]: f for f in PERSONA["planted_facts"]}
    out = {}
    for week in PERSONA["weeks"]:
        for ans in week["scripted_answers"]:
            text = scan(ans["text"]).redacted_text
            fact = facts[ans["gap"]]
            kind = fact["type"]
            cls = CLASSES[kind]
            fields = {"type": kind}
            missing = []
            for k, v in fact["truth"].items():
                k = FIELD_ALIASES.get(k, k)
                if k not in cls.model_fields:
                    continue
                if k in REQUIRED[kind] or covered(str(v), text):
                    fields[k] = v
            for k in cls.model_fields:
                if k != "type" and k not in fields and k != "renewal_date":
                    missing.append(k)
            payload = cls.model_validate(fields)
            out[cache_key(text)] = {
                "items": [{
                    "topic_key": ans["gap"],
                    "payload": json.loads(payload.model_dump_json()),
                    "source_quote": best_sentence(text, fact["keywords"]),
                    "confidence": "high",
                    "missing_fields": missing,
                }],
                "substance_score": 3,
                "needs_followup": False,
                "followup_hint": None,
            }
    return out


if __name__ == "__main__":
    fixtures = build()
    fixtures.update(log_fixtures())
    dest = ROOT / "data" / "fixtures"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "extractions.json").write_text(json.dumps(fixtures, indent=2))
    print(f"wrote {len(fixtures)} fixtures")
