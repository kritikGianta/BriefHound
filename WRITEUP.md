# BriefHound: write-up

## Architecture

BriefHound is one LangGraph `StateGraph` over a typed `AgentState`, run by FastAPI and a
command-line interface (CLI). The graph runs in this order:

1. `recall` loads saved preferences.
2. `intake` parses the request into a Pydantic `HiringRequest` and judges whether it is clear.
3. If the request is unclear, `clarify` pauses for answers and the graph returns to `intake`.
4. `plan` picks title variants and filters. If the user asked to review it, `review_plan` pauses
   once so they can approve or edit the plan before any API call.
5. `fetch` lets the model call a `search_jobs` `@tool`. If fewer than 10 relevant postings come
   back, the graph returns to `plan` with a broader search (at most 2 retries).
6. `compute_metrics` calculates the statistics in plain Python.
7. The `Send` API fans out to parallel `analyze_batch` nodes of 50 postings each.
8. `merge_skills` combines the batch results.
9. `write_brief` produces a `MarketBrief` in JSON and Markdown.
10. `remember` updates long-term memory.

State is checkpointed to SQLite. Preferences such as currency, work mode and country, plus recent
searches, live in a LangGraph `SqliteStore`. Both sit on a Docker volume.

The main rule is that **the model writes words and Python owns numbers**:

- Counts, medians, quartiles, shares and recency are computed deterministically.
- The model receives an evidence table (key, value, postings behind it). It writes insights that
  cite evidence keys.
- Python derives each confidence tag from the cited evidence: High ≥ 25 postings, Medium ≥ 10,
  otherwise Low. It uses the smallest count among the cited rows.
- Python rejects any insight that quotes a number not found in the evidence.
- Each evidence row also carries the ids of the postings it counts, recorded with the same rules
  as the statistics. Every insight therefore opens the exact postings behind its figures.

The models are a fallback chain: Gemini Flash-Lite, then Groq gpt-oss-120b, then Gemini Flash.
The job data comes from Adzuna, with Jooble as the fallback. Every response is cached and each run
has a call budget, which keeps the free tiers usable.

## Human in the loop

`intake` returns structured output: the parsed request, `is_clear` and up to three questions. A
conditional edge sends unclear requests to `clarify`. That node calls `interrupt()` before doing
anything else, so it can safely re-execute when the run resumes.

The checkpointer saves the paused thread, so the pause survives a server restart. The UI streams
progress over Server-Sent Events (SSE). It shows the questions with suggested answers and resumes
the run with `Command(resume=answers)` on the same `thread_id`.

Clarification is capped at two rounds. Vague answers ("not sure") are accepted and turned into
explicit assumptions in the run notes, so the agent never loops.

A second, optional pause lets the user approve or edit the search plan (titles, location, date
range) before any job-board call. It is opt-in per run because it adds a step:

- The web workspace switches it on by default; the API and CLI default to off.
- It fires only on the first plan, never on broadened retries.
- Edits pass through the same validators as model output.

Each interrupt carries a `kind`, so a client knows which form to show.

The web app is split the way a product would be:

- `/` is a marketing page whose sample figures are checked against `samples/` by a test.
- `/app` is the workspace. An SVG of the graph lights up node by node from the server's `step`
  events, and a test checks the drawing against the compiled graph.
- `/briefs` holds finished briefs and history.

## Failure modes and how they are handled

| Failure | Handling |
|---|---|
| Malformed model output | Pydantic validation, one repair retry, then the next model |
| Model rate limits, overload or timeouts | Skip to the next model at once |
| All models down | The run still completes: a rule-based parser, a direct search and a template brief, with the outage noted in the run notes |
| Model skips the tool call | `fetch` runs the planned searches directly |
| Job API errors, 429s or empty results | Backoff and retries, then the next provider; errors never echo keys |
| Thin results | Up to two broader searches (longer window, more titles, then country-wide); afterwards Low-confidence tags and a caveat |
| Zero postings | An honest "no data" brief |
| Duplicate and off-target postings | Normalised deduplication, plus a title relevance filter |
| Messy pay | Hour, month and year figures are annualised and currencies are converted. Provider estimates and implausible values are dropped, and the brief says how many postings disclosed pay |
| Hallucinated figures | Removed by the number check |
| Client disconnect | The run finishes on the server; the page recovers it from the checkpoint |

There are 134 offline tests using fake models and providers. They cover each of these paths,
including a 250-posting batched run and a resume after a restart.

## Known limits

- The job APIs return snippets of about 500 characters, so skills are undercounted. Skill shares
  are therefore reported over postings that name at least one skill.
- Postings measure demand, not candidate supply, so the hiring outlook is a demand-side heuristic
  and is labelled that way.
- Pay disclosure is sparse in some markets, India in particular.

## What's next

1. **Richer data:**
   - fetch full descriptions for a sample of postings to fix skill coverage;
   - add a third provider (for example USAJobs or Reed) for country coverage.
2. **Supply signal:** add candidate-side data, such as LinkedIn talent insights or Joveo's own
   applicant flow, so the outlook reflects demand against supply.
3. **Trends:** store briefs over time and report the week-on-week change in demand and pay.
4. **Evaluation:**
   - a labelled set of requests and expected outcomes to score clarification precision, relevance
     filtering and brief faithfulness;
   - LangSmith tracing in production.
5. **Production hardening:**
   - Postgres checkpointer and store;
   - authentication in place of anonymous ids;
   - a job queue for runs;
   - per-tenant quotas.
