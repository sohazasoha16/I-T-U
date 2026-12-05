"""Build data/fixtures/extractions.json from the persona file.

For each scripted answer we create the extraction a good model would return.
A payload field is included only if most of its words appear in the answer,
so an item never claims more than the person said. Answers that contain a
secret are skipped here: step 3 redacts them first and gets its own fixture.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.llm import cache_key  # noqa: E402
from app.models import AccessPayload, PersonPayload, ResourcePayload  # noqa: E402

PERSONA = json.loads((ROOT / "data" / "persona_james.json").read_text())
CLASSES = {"access": AccessPayload, "resource": ResourcePayload, "person": PersonPayload}
REQUIRED = {"access": ["system"], "resource": ["name"], "person": ["name_or_role", "topic"]}
FIELD_ALIASES = {"renewal": "renewal_note"}
SECRET_MARKERS = [s for s in PERSONA["secret_test_strings"]["must_redact"]]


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


def build() -> dict:
    facts = {f["topic_key"]: f for f in PERSONA["planted_facts"]}
    out = {}
    for week in PERSONA["weeks"]:
        for ans in week["scripted_answers"]:
            if any(s in ans["text"] for s in SECRET_MARKERS):
                continue
            fact = facts[ans["gap"]]
            kind = fact["type"]
            cls = CLASSES[kind]
            fields = {"type": kind}
            missing = []
            for k, v in fact["truth"].items():
                k = FIELD_ALIASES.get(k, k)
                if k not in cls.model_fields:
                    continue
                if k in REQUIRED[kind] or covered(str(v), ans["text"]):
                    fields[k] = v
            for k in cls.model_fields:
                if k != "type" and k not in fields and k != "renewal_date":
                    missing.append(k)
            payload = cls.model_validate(fields)
            out[cache_key(ans["text"])] = {
                "items": [{
                    "topic_key": ans["gap"],
                    "payload": json.loads(payload.model_dump_json()),
                    "source_quote": best_sentence(ans["text"], fact["keywords"]),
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
    dest = ROOT / "data" / "fixtures"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "extractions.json").write_text(json.dumps(fixtures, indent=2))
    print(f"wrote {len(fixtures)} fixtures")
