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

## The current design
- Item types: Access (system, who grants, how to request, wait, renewal, pointer to credential),
  Resource (name, URL, purpose, when to use, known catch), Person (role, topic, how to reach, best time).
- Weekly cycle: find gaps (code) -> ask 3-5 questions (LLM phrases) -> one follow-up if vague ->
  draft items -> person approves/edits/rejects -> report + knowledge update.
- Question playbook: story, exception, who/where, newcomer trap, hidden rule, counterfactual, teach-back.
  Answer scored for substance (specific, example, exception, names); one follow-up max.
- Anti-rubber-stamping: person answers first (no AI anchoring), drafts show source quote,
  occasional planted wrong draft to measure review quality.
- Security: pointers only, secret detection and redaction, visibility (private/team/successor),
  managers see coverage not private answers, no surveillance (browsing-history hints only as opt-in stretch).
- JumpCloud (IT identity platform) is adjacent and complementary, not a competitor. What the
  mentor meant by "JumpCloud" is still an open question. Competitor claims are unverified.

## Persona and evaluation (data/persona_james.json)
- James: new software developer on a fictional company's digital engineering team (Ironbark
  Resources). His first weeks build the guide. Alisa is the next hire who asks it questions.
- 10 planted hidden facts (F1-F10) over 4 scripted weeks. Questions per week: 5, 2, 3, 1.
- Traps: fake token in week 2 (redaction test), one planted wrong draft in week 1,
  licence/repo item past its review date by week 3 (staleness).
- Alisa's 8 questions: 5 answerable, 3 must return "I don't know, ask James".
- Metrics: planted facts recovered, questions per week, successor Q&A accuracy, review quality.

## Build plan and status
1. DONE  Data model, SQL schema, LLM schemas, persona with planted facts.
2. DONE  Walking skeleton: question -> answer -> draft -> confirm -> save, from fixtures.
3. NEXT  Gap finder + question picker; secret redaction; confirm screen (UI).
4. TODO  Weekly report generation and knowledge update; staleness; planted wrong drafts.
5. TODO  Successor Q&A (confirmed items only, citations, "don't know" routing).
6. TODO  Metrics chart and demo polish; recorded backup of the demo.
Suggested stack: Python, SQLite, FastAPI, a simple React or Streamlit front end, an LLM with
structured output at temperature 0, cache LLM calls by normalised input + knowledge version.
No real LLM client yet; fixtures only. Provider not chosen.

## Demo (about 3 minutes)
Week 1: five questions, wrong draft caught. Week 2: password redacted, pointer offered.
Week 3: stale item re-confirmed. Week 4: one question, then Alisa asks the guide; two answers cited,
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
  (https://claude.ai/artifact/TeMyZepZyUyZA4Nz5ibyxB). It still shows the old mining persona
  in places; this file and `data/persona_james.json` are the up-to-date source.
