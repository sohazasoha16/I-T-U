# Project context

## The challenge
"Challenge 1: Humans in the loop": How might we design AI-enabled work so people stay
meaningfully in the loop, using their judgement to shape and improve what AI does, rather than
rubber-stamping it? Brief: use AI to remove tasks people dislike while keeping the fulfilling
parts, with a context-keeping element and a use-case scenario.

Judging notes: works / market fit / creativity; clear articulation of the human experience;
how it fits the wider system and other departments. Team criteria: technically innovative,
working prototype, solves a real problem. The team wants to genuinely help someone, wants
novelty, and wants less manual typing of repetitive items.

## How the idea evolved (so you do not re-propose rejected ones)
1. Tutoring "context keeper": rejected, single-user tool.
2. "Care Passport" for carers: rejected, tools like KnowingMe already exist.
3. Email drafting for high-volume repetitive inboxes (libraries, Family Court of WA) with
   green/orange/red per-question colouring: documented in the Google Doc "I, T & U"; set aside.
4. Brainstormed alternatives, chose the knowledge exit interview.
5. CURRENT: a weekly check-in that asks a few questions about the person's week, writes their
   weekly report, and builds a confirmed living knowledge base (access, resources, people)
   for onboarding and handover. Questions shrink as knowledge builds.

## The input is the person's own log (2026-12-05)
James writes bullet points about his week. Nothing is asked out of thin air any more - every
question is about a line he wrote.
- `app/worklog.py` matches each line to confirmed knowledge with stemmed word overlap against
  what we call the item (plain code, no LLM, threshold 0.6). No match -> `new`; match ->
  `repeat`, carrying the item it is about. One-off exceptions are never matched against.
- New line: "You wrote: '...' That is new here - how did you do it, step by step?" The box
  leads; the options are escape hatches.
- Repeat line: "You wrote: '...' You have done this before - how was it done this time?"
  Options: the usual way (one click, re-confirms, no LLM call) / almost the same, one thing
  was different / a completely new way / skip.
- Anything other than "the usual way" is followed by ONE decision question: "Should that
  become how we do X from now on, or was it a one-off?" It is a choice, not an essay
  (`allow_free_text=False`), and it is asked immediately after the line it is about.
  - replace -> the draft gets `replaces`, and confirming it marks the old item `superseded`
  - exception -> the draft gets `exception_to`, and the recorded procedure is untouched
  Neither changes anything until the person confirms the draft (rule 2).
- New item type `procedure`: name + `steps` (the pipeline of actions). Its key field is
  `steps`, and the screen edits them one per line.
- The role checklist still exists, but only to say what is "still open" in the report. The
  weekly questions come from the log.

## The current design
- Item types: Access (system, who grants, how to request, wait, renewal, pointer to credential),
  Resource (name, URL, purpose, when to use, known catch), Person (role, topic, how to reach, best time).
- Weekly cycle: find gaps (code) -> ask 3-5 questions (LLM phrases) -> the person answers by
  picking an option or typing -> one follow-up if vague -> draft items -> person approves/
  edits/rejects -> report + knowledge update.
- Question playbook: story, exception, who/where, newcomer trap, hidden rule, counterfactual, teach-back.
  Answer scored for substance (specific, example, exception, names); one follow-up max.
- Anti-rubber-stamping: person answers first (no AI anchoring), drafts show the source quote,
  and a field the answer does not back up is flagged for a second look. No deliberately wrong
  drafts: they were tried in step 4 and dropped on 2026-12-05 as confusing. Review quality is
  measured from real decisions instead.
- Security: pointers only, secret detection and redaction, visibility (private/team/successor),
  managers see coverage not private answers, no surveillance (browsing-history hints only as opt-in stretch).
- JumpCloud (IT identity platform) is adjacent and complementary, not a competitor. What the
  mentor meant by "JumpCloud" is still an open question. Competitor claims are unverified.

## Step 3 decisions (gap finder, question picker, redaction)
- Gap reasons: `missing` (nothing usable; a rejected item counts as nothing), `vague` (confirmed
  but a key field is empty), `stale` (past its review window), `new` (a topic mentioned that is
  not on the checklist). An unreviewed draft suppresses the gap, so nothing is re-asked while
  the person still has it to confirm.
- Key fields = the optional fields a successor cannot act without: access `who_grants`,
  resource `purpose`, person `how_to_reach`. Missing one of those makes the item vague.
- Stale means days since `last_confirmed` is GREATER than the item's `review_after_days`; the
  window comes from the role checklist when the item is created.
- Gaps sort by priority, then stale before missing before vague before new, then topic key.
- Budget: 5 questions in week 1, 3 after that, never more than there are gaps. Questions shrink
  because gaps shrink. One follow-up at most, only when `needs_followup` or substance < 2.
- The picker's week-1 choice is not the same five topics as James's scripted week 1: the script
  is handwritten for the demo, the picker goes strictly by priority. Step 4 decides whether the
  demo follows the picker or the script.
- Redaction: a keyword alone never redacts. There must be a credential-shaped value, so
  "the licence key sits in the IT licence portal" is kept (it is the pointer we want) while
  "login ... is james / Winter2026!" is replaced by `[redacted:credentials]`. Shapes covered:
  login pairs, keyword assignments, private keys, JWTs, AWS keys, `gh*_`/`sk-` tokens, bearer
  tokens, long high-entropy strings. Findings carry offsets into the original text.
- `service.answer()` redacts before the text reaches the LLM or the database, sets `redacted`,
  and writes a `redact_secret` audit row. The secret answer now has a fixture keyed on its
  REDACTED text, so week 2 runs end to end and no secret is written to disk.

## Answering by choosing, not typing (step 3)
Most weeks the honest answer is "same as last time", and retyping that is exactly the manual
work this tool is meant to remove. So every question carries options chosen by plain code,
plus a comment box for anything they do not cover.
- A topic we already know something about (gap reason `stale` or `vague`) is a REPEAT question:
  "Same as usual" / "Almost the same, something was different" / "Completely different this
  time" / "I asked someone" / "It did not come up this week".
- A first-time topic (`missing`, `new`) and every follow-up get the escape hatches only:
  "I asked someone" / "Has not come up yet" / "I do not know yet". The person's own words are
  the point, so the box is the main path.
- Each option carries an outcome that code acts on, never the label: `reconfirm` (stamp what is
  already known), `detail` (the comment IS the answer and must not be empty), `skip` (recorded,
  gap stays open).
- "Same as usual" re-confirms every confirmed or stale item on that topic: no typing, no LLM
  call, no second item, and the stale gap closes. It is written as an `approve` review event
  plus a `reconfirm` audit row. This is the staleness loop that step 4 was going to add.
- A comment on a reconfirm or a skip is kept as a note and is NOT mined for items: nothing was
  claimed to have changed, and inventing knowledge from "took 3 days again" would break rule 1.
  Step 4 can revisit that when the weekly report needs it.
- A repeat question shows what we already hold and when it was last confirmed. Nobody can
  re-confirm what they cannot see.
- `svc.respond()` is the single way in: option, comment, free text or any mix. Secrets are
  redacted on every path.

## The screen (redesigned 2026-12-05)
Three steps, shown as pills at the top: Your week -> Questions -> Confirm.
- Step 1 is the person's own log: a box they type into or a .txt/.md they upload, parsed
  by `entries_from_text`. The demo prefills it with James's week, but nothing stops them
  replacing it. The questions are only asked once they hand it in.
- Step 2 shows one question at a time with Back / Next, so they can move through the log
  in any order; an already answered question is shown read-only with what they said.
- A line is shown ONCE, as the card's heading. The question text no longer quotes it back
  (`_LOG_NEW` / `_LOG_REPEAT` in llm.py), because the line is always on screen beside it.
- A repeat question is two columns: "What we do now" (the recorded pipeline) beside
  "This time" (the three choices). "The usual way" is a primary button that answers
  immediately - one click really is one click. The other two reveal a prefilled box.
- The answer box is prefilled with James's scripted answer for that line, found by the
  text of the line rather than our entry id, since the log can be typed.
- Confirm card buttons: "Looks right" primary, "Save my edits" secondary, "Drop it" quiet.
- Styling is injected CSS in the app (`STYLE`), because Streamlit only reads
  `.streamlit/config.toml` from the directory it is run in.

## The confirm screen (step 3)
- `app/review.py` holds the logic and is tested; `scripts/confirm_app.py` is a thin Streamlit
  view over it. The screen runs the week in order: answer the questions, then confirm the
  drafts. `demo.week_session(n)` plays weeks 1..n-1 and asks week n's questions, so week 3
  really is a repeat week with real stale items.
- One draft at a time, never a list with an "approve all" button. Each card shows the question
  that was asked, the person's own sentence, the AI's fields in editable boxes, and three
  choices: save and confirm, looks right as it is, not right - drop it.
- Anti-rubber-stamping: a field whose words are not backed by the answer is flagged in red
  ("read this one again"). Fields that only name the thing (`system`, `name`, `name_or_role`,
  `topic`, `url`) are not checked, because the wording rarely matches word for word.
  The same check runs when the draft is stored, so the report can count them.
- A form that comes back unchanged is recorded as an approval, not an edit, so the review
  metric is not inflated. A blank box clears the field. Time on each card is recorded.
- `run_week(..., auto_approve=False)` leaves the drafts for a person; the scripted demo keeps
  auto-approving. `db.connect()` now sets `check_same_thread=False`: Streamlit reruns the
  script on a new thread holding the same connection.

## The weekly report (step 4)
- `app/report.py` builds `WeeklyReport` from stored rows only and renders markdown. The demo
  prints it; the screen shows it when the week is done, with a download button. Sections:
  what was added, corrected, dropped, re-confirmed without typing, your notes, still open,
  and the week in numbers.
- "Still open" says WHY each topic is open (nothing recorded yet / due for a re-check /
  we have it but a key field is blank), so a topic that was just added but is missing
  `purpose` does not read as though nothing was saved.
- Numbers in the report are counted, never estimated (rule 8): questions asked and answered,
  one-click answers, checklist coverage, drafts reviewed and changed.
- NO deliberately wrong drafts. They existed briefly and were removed: a fake error is
  confusing, and it measures how people react to a trap rather than how they review.
- What is measured instead is real. When the model writes a field the person's answer does
  not back up, `app/support.py` says so, the item is stored with `unsupported_at_draft`, and
  the review event carries `was_flagged`. `review_quality` then counts how many of those
  drafts the person actually edited or rejected - `flagged_catch_rate` is None, not 0, when
  none were flagged.
- `app/support.py` holds the text-coverage check so both the confirm screen and the service
  use the same judgement (and to keep service and review from importing each other).

## Known rough edges (after the log redesign)
- Two repeat option sets now exist: `WORK_REPEAT_OPTIONS` (log line, keys as_usual/almost/
  new_way/skip) and `REPEAT_OPTIONS` (a checklist topic due for a re-check, keys same/almost/
  different/asked/not_this_week). They should probably be one set.
- `run_week` and `scripted_answers` are the old checklist-driven path. Still used by the
  step 2-4 tests; delete both when the checklist questions go.
- The 10 planted facts were written for that old path, so a log run only covers F1, F6 and
  F9. Either extend the work log to carry all ten, or retire the planted-fact metric.
- A `new` log line gets `topic_key = log.<entry id>` until the extraction names a real topic.

## Known rough edges
- A topic re-asked in a later week creates a SECOND confirmed item for that topic rather than
  updating the first (week 3 does this for `access.source_repo`). Coverage and gaps are right,
  but step 5 must decide which item the successor Q&A cites.
- The offline question templates build the topic phrase from the topic key
  ("Did you need access to source repo this week?"). A real LLM replaces the template; the
  checklist labels are written as headings, not sentence fragments.

## Persona and evaluation (data/persona_james.json)
- James: new software developer on a fictional company's digital engineering team (Ironbark
  Resources). His first weeks build the guide. Alisa is the next hire who asks it questions.
- Topics are a developer's first weeks: repo access, VPN, staging, the deploy runbook, the
  CI pipeline, incidents, releases, code review, the IT helpdesk, security review, payroll.
  The old mining persona (pits, blasts, FIFO camp rooms) was replaced on 2026-12-05; nothing
  in the code should mention it, and the default department is now `digital_engineering`.
- 10 planted hidden facts (F1-F10) over 4 scripted weeks. Questions per week: 5, 2, 3, 1.
- Traps: fake login in week 2 (redaction test), `access.source_repo` past its 90-day review
  by week 3 (staleness). The weeks carry no `planted_wrong_drafts` key any more.
- A fact's keywords must appear BOTH in its scripted answer (step 1 test) and in the confirmed
  item's payload (`facts_recovered`). A word that only ever appears in the sentence, never in
  a field, cannot be a keyword.
- Alisa's 8 questions: 5 answerable, 3 must return "I don't know, ask James".
- Metrics: planted facts recovered, questions per week, successor Q&A accuracy, and review
  quality (drafts reviewed, changed, and flagged drafts the person changed).

## Build plan and status
1. DONE  Data model, SQL schema, LLM schemas, persona with planted facts.
2. DONE  Walking skeleton: question -> answer -> draft -> confirm -> save, from fixtures.
3. DONE  Gap finder (`app/gaps.py`), question picker (`app/questions.py`), secret redaction
         (`app/redaction.py`), confirm screen (`app/review.py` + `scripts/confirm_app.py`).
         Tests: `tests/test_step3.py`, `tests/test_step3_confirm.py`,
         `tests/test_step3_options.py` (answering by choosing).
4. DONE  Weekly report (`app/report.py`), knowledge update, review-quality and coverage
         metrics (`app/metrics.py`). Tests: `tests/test_step4.py`.
         (Staleness landed in step 3: a repeat question's "same as usual" re-confirms.)
5. NEXT  Successor Q&A (confirmed items only, citations, "don't know" routing). It must
         pick between a procedure and its one-offs, and never cite a superseded one.
6. TODO  Metrics chart and demo polish; recorded backup of the demo.
Suggested stack: Python, SQLite, FastAPI, a simple React or Streamlit front end, an LLM with
structured output at temperature 0, cache LLM calls by normalised input + knowledge version.
No real LLM client yet; fixtures only. Provider not chosen.

## Demo (about 3 minutes)
Week 1: five questions, then confirm each draft against your own words. Week 2: password
redacted, pointer offered.
Week 3: stale item re-confirmed in one click, nothing retyped. Week 4: one question, then Alisa asks the guide; two answers cited,
unknowns routed to James, nothing invented. Close on questions-per-week chart and planted-facts score.

## Open questions
- What did the mentor mean by "JumpCloud"?
- Which competitor products to verify and name in the pitch?
- Which other departments to show (only as a `department` field)?
- How to handle knowledge owned by a team rather than one person?

## Team and working preferences
- Repo: https://github.com/sohazasoha16/I-T-U (the user pushes it themselves; Windows, PowerShell, OneDrive).
- The user wants plain, direct answers, no padding, and no invented numbers.
- The spec lives in a Claude Doc "Weekly Knowledge Check-in: onboarding tool"
  (https://claude.ai/artifact/TeMyZepZyUyZA4Nz5ibyxB). It still shows the old mining persona;
  this file and `data/persona_james.json` are the up-to-date source.
