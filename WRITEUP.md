# BriefHound: write-up

## Architecture

One LangGraph `StateGraph` over a typed `AgentState`, served by FastAPI and a CLI:

`recall` → `intake` → (`clarify` ⟲) → `plan` → (`review_plan`) → `fetch` (⟲ `plan`, at most 2
broader retries) → `compute_metrics` → `analyze_batch` ×N via `Send` → `merge_skills` →
`write_brief` → `remember`.

Every routing decision is a conditional edge: clarify or skip, review the plan or search, fetch
again or analyse, and stop broadening when a retry would repeat an earlier search. State is
checkpointed to SQLite. A LangGraph `SqliteStore` remembers preferences such as currency across
runs.

**State** groups what the user meant (`request`, `clarifications`, `assumptions`), what was searched
(`search_plan`, `search_attempts`, `postings`), the numbers (`metrics`, `skills`, `posting_index`,
which records the postings behind each figure) and the output (`brief`, `run_log`). Lists that grow
over rounds or parallel batches use append reducers, so a retry or a batch adds to them instead of
overwriting.

**Why this shape:**

- Decisions sit on edges, not inside prompts, so each one is visible, testable and capped by
  counters in state (two clarify rounds, two retries), not by the model.
- Model steps (intake, plan, fetch, skills, wording) are separate nodes from pure-Python steps
  (metrics). A wrong model answer can't change a number.
- Each node is a checkpointed step, so a pause resumes exactly where it stopped. Skill extraction
  is split into `Send` batches, so 250 postings fit the context window and run in parallel.

The main rule is that **the model writes words and Python owns numbers**:

- The model sees an evidence table and writes insights that cite its keys. Python sets each
  confidence tag from the cited rows (High ≥ 25 postings, Medium ≥ 10) and drops any insight that
  quotes a number not in the table.
- Each row carries the ids of the postings it counts, so every insight opens its own postings.

Models form a fallback chain (Gemini Flash-Lite, Groq gpt-oss-120b, Gemini Flash). Adzuna is the
main job source, Jooble the fallback, and responses are cached under a per-run call budget.

## Human in the loop

`intake` returns a structured judgement: the parsed request, `is_clear` and 1–3 questions. When
the request is unclear, `clarify` calls `interrupt()` before anything else, so it can safely
re-run on resume. The user answers in the web app or CLI, and the run resumes with
`Command(resume=answer)` on the same `thread_id`. A paused run survives a server restart.

Vague answers become recorded assumptions, and clarification stops after two rounds.

A second, optional pause shows the search plan before any API call. The user can approve it or
edit the titles, the jobs to leave out, the location and the date range. Edits pass through the
same validators as model output, and the pause never repeats on broadened retries.

## What it gets wrong, and why

Live runs on requests outside the samples showed these weaknesses:

- **Relevance is word-based.** "Staff Nurse" reduces to "nurse", so veterinary and dental nurses
  counted as registered nurses and skewed pay and employer figures. I added plan-level exclusions
  chosen by the model and editable by the user, but they depend on the model's judgement. In one
  run it tried to exclude "principal", a seniority, so seniority words are now ignored.
- **Recommendations over-trusted thin data.** The agent suggested "Nurse Case Manager" (the most
  common title) and lead skills drawn from 2 of 34 postings. The title must now name the requested
  job, and lead skills need at least 5 postings that name skills.
- **Zero matches still got a market verdict.** For "Underwater welder, Aberdeen", 243 postings were
  fetched and none matched, yet the brief said "Competitive" because the job board's total counted
  every loose match. Demand is now scaled by the relevant share. Thin evidence gets a stated
  low-confidence outlook, and zero matches get a no-data brief written without the model.
- **A retry could repeat itself.** Once a search was country-wide over 90 days, the second retry
  had nothing wider to try. The graph now skips it.

Two problems remain:

- The job APIs return about 500-character snippets, so skills are undercounted; in one run only 1
  posting in 27 named any skill.
- Postings measure demand, not candidate supply, so the outlook is a demand-side heuristic.

The 149 offline tests cover each failure above, plus API outages, malformed model output and a
250-posting batched run.

## What's next

1. **Better relevance:** a cheap model pass that labels each distinct title as the same job or
   not, scored against a labelled set.
2. **Richer data:** full descriptions for a sample of postings (skill coverage) and a third provider.
3. **Supply signal:** candidate-side data such as Joveo's applicant flow, to measure demand
   against supply.
4. **Evaluation and operations:** LangSmith tracing, brief-faithfulness checks, a Postgres
   checkpointer, authentication and per-tenant quotas.
