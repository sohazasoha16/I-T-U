# Weekly knowledge check-in (hackathon prototype)

Read `docs/CONTEXT.md` first for the challenge, the idea, decisions made and what is next.

## What this is
A weekly AI check-in asks a person a few short questions about their week, produces their
weekly report, and builds a confirmed "how things work here" knowledge base (access, resources,
people) for onboarding and handover. Questions get fewer as knowledge builds. The person
confirms every item. Hackathon challenge: "Humans in the loop".

## Commands
- Tests: `python -m pytest -q tests -p no:cacheprovider`
- Demo (James, week 1, from fixtures): `python -m app.demo`
- Rebuild fixtures after changing `data/persona_james.json`: `python scripts/build_fixtures.py`
- Windows + OneDrive: keep `-p no:cacheprovider` (pytest cache gets "access denied").

## Layout
- `app/models.py`  Pydantic models = single source of truth (items, LLM contracts)
- `app/schema.sql` SQLite schema, mirrors the models
- `app/db.py`, `app/service.py`, `app/llm.py`, `app/metrics.py`, `app/demo.py`
- `data/persona_james.json` test data AND demo script AND evaluation set
- `data/fixtures/` offline LLM fixtures (generated, do not hand-edit)
- `data/schemas/` JSON schemas exported by tests
- `scripts/build_fixtures.py`, `tests/`

## Rules (do not break these)
1. Plain code decides gaps, staleness, permissions and what is allowed. The LLM only phrases
   questions and extracts draft items from answers.
2. Nothing is knowledge until a person confirms it. Only `confirmed` items are used for answers.
3. Never store passwords, tokens or keys. Store only pointers ("in the company password vault").
   Secrets must be redacted BEFORE an answer is saved or sent to the LLM.
4. The successor Q&A answers only from confirmed items, cites them, and says
   "I don't know, ask <person>" otherwise. A wrong confident answer is worse than "don't know".
5. Every LLM call goes through the `LLM` protocol so tests and demo run offline from fixtures.
   Missing fixtures raise `MissingFixture`; never invent output.
6. Every create, edit, approve, reject is written to `audit_log`. Never update or delete audit rows.
7. All data is fictional. Never use real people, emails or systems.
8. Do not claim measured benefits we have not measured. Report only numbers the tests produce.

## Conventions
- Python 3.10+, Pydantic v2, SQLite via plain `sqlite3`. Keep functions small and tested.
- Add a test for every behaviour. Run the full suite before finishing.
- Commit style: short imperative subject, e.g. "Step 3: gap finder and secret redaction".
