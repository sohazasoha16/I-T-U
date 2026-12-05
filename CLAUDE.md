# Weekly knowledge check-in (hackathon prototype)

Read `docs/CONTEXT.md` first for the challenge, the idea, decisions made and what is next.

## What this is
Every week the person writes what they did, in bullet points. The system reads that log and
asks about those lines only: a line we hold nothing for is asked for its steps; a line that
repeats a recorded procedure is asked how it went THIS time (as usual / almost the same /
a new way), and when something changed, one more question decides whether that becomes how
it works from now on or was a one-off. Out of it come their weekly report and a confirmed
"how things work here" guide (procedures, access, resources, people) for onboarding and
handover. The person confirms every item. Hackathon challenge: "Humans in the loop".

## Commands
- Tests: `python -m pytest -q tests -p no:cacheprovider`
- Demo (James's four weeks from his log, from fixtures): `python -m app.demo`
- Weekly check-in screen (hand in your log, answer, confirm):
  `streamlit run scripts/confirm_app.py` (run it from this directory so
  `.streamlit/config.toml` applies)
- Rebuild fixtures after changing `data/persona_james.json`: `python scripts/build_fixtures.py`
- Windows + OneDrive: keep `-p no:cacheprovider` (pytest cache gets "access denied").

## Layout
- `app/models.py`  Pydantic models = single source of truth (items, LLM contracts)
- `app/schema.sql` SQLite schema, mirrors the models
- `app/db.py`, `app/service.py`, `app/llm.py`, `app/metrics.py`, `app/demo.py`
- `app/worklog.py` matches each log line to what we already hold (new vs repeat)
- `app/gaps.py` gap finder, `app/questions.py` question picker, `app/redaction.py` secret scan
- `app/review.py` confirm-screen logic (tested); `scripts/confirm_app.py` the Streamlit screen
- `app/report.py` weekly report, `app/metrics.py` measurement, `app/support.py` text checks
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
