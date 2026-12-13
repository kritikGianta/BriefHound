# BriefHound

**Evidence-backed talent market briefs, sniffed out from real job postings.**

BriefHound is a human-in-the-loop talent market agent built on LangGraph and LangChain. You give it
a hiring request such as *"Data Analyst, Bangalore"*. It asks one to three clarifying questions if
the request is vague, can pause again so you approve or edit its search plan, pulls live postings
from job boards through tool calls, and returns a client-ready brief in JSON and Markdown. The
brief covers demand, pay, skills and hiring outlook. Every insight carries a confidence tag and the
number of postings behind it, and opens the list of those postings.

- **Web app** (open http://localhost:8000 after starting the app):
  - `/` is the product site: what it does, how it works, the two samples.
  - `/app` is the workspace. You type a request, answer the agent's questions and approve or edit
    the search plan, and you can watch the run move through the LangGraph graph as it happens.
  - `/briefs` (**Your briefs**) shows finished briefs with charts, downloads and your search
    history. Clicking an insight lists the postings behind it.
- **CLI:** `python cli.py "Data Analyst, Bangalore"`.
- **API:** a FastAPI backend with Server-Sent Events. OpenAPI docs are at `/api/docs`.

Sample output for the two required requests is in [`samples/`](samples/):

| Sample | What happened | Result |
|---|---|---|
| [`clear-data-analyst-bangalore`](samples/clear-data-analyst-bangalore/brief.md) | Clear request, no questions | 76 relevant postings, median INR 15.25 lakh/yr (6 disclosed), *Competitive* |
| [`ambiguous-engineer-texas`](samples/ambiguous-engineer-texas/brief.md) | Asked 2 questions (which engineer, which city), answered "Software engineer, based in Austin" | 84 relevant postings of ~1,030, median USD 135k/yr (15 disclosed), *Competitive* |

Each sample folder has `brief.json`, `brief.md` and `interaction.json` (the questions, the answer
and the progress log). `brief.json` includes the evidence table with the posting ids behind every
figure. The numbers quoted on the landing page are tagged with the sample field they come from, and
a test fails if they drift.

---

## Quickstart (Docker)

You need Docker Desktop and free API keys: Google AI Studio and/or Groq for the models, and
Adzuna and/or Jooble for the job data.

```bash
git clone https://github.com/kritikGianta/BriefHound.git
cd BriefHound
cp .env.example .env          # PowerShell: Copy-Item .env.example .env
# fill in the keys in .env
docker compose up --build -d
```

Open **http://localhost:8000**.

| Task | Command |
|---|---|
| Follow logs | `docker compose logs -f app` |
| Run the tests | `docker compose exec app pytest` |
| Lint | `docker compose exec app ruff check .` |
| Check every configured model | `docker compose exec app python -m briefhound.diagnostics` |
| CLI run | `docker compose exec app python cli.py "Data Analyst, Bangalore"` |
| CLI run with a scripted answer | `docker compose exec app python cli.py "Engineer, Texas" --answer "Software engineer, Austin"` |
| CLI run that pauses for plan approval | `docker compose exec app python cli.py "Data Analyst, Pune" --review-plan` |
| Live-reload while developing | `docker compose watch` |
| Stop (cache, checkpoints and memory persist) | `docker compose down` |
| Wipe all saved data | `docker compose down -v` |

Without Docker (Python 3.12):

```bash
pip install -r requirements.txt -r requirements-dev.txt
# set DATA_DIR=./data in .env
uvicorn briefhound.web:app --reload
```

The app refuses to start without at least one model key and one jobs key, and says which one is
missing.

---

## How it works

```mermaid
flowchart TD
    S([START]) --> recall[recall<br/><i>load saved preferences</i>]
    recall --> intake[intake<br/><i>structured parse + is it clear?</i>]
    intake -- unclear and rounds left --> clarify[clarify<br/><b>interrupt&#40;&#41;</b> 1-3 questions]
    clarify --> intake
    intake -- clear, or out of rounds --> plan[plan<br/><i>title variants, filters</i>]
    plan -- review asked, first plan only --> review[review_plan<br/><b>interrupt&#40;&#41;</b> approve or edit]
    review --> fetch
    plan -- otherwise --> fetch[fetch<br/><i>model calls search_jobs tool</i>]
    plan -- retry would repeat an earlier search --> metrics
    fetch -- "< 10 relevant and retries left" --> plan
    fetch -- enough, or 2 retries used --> metrics[compute_metrics<br/><i>pure Python</i>]
    metrics -- Send per batch of 50 --> batch[analyze_batch ×N<br/><i>skill extraction, in parallel</i>]
    batch --> merge[merge_skills]
    metrics -- no postings --> merge
    merge --> brief[write_brief<br/><i>narrative from evidence table</i>]
    brief --> remember[remember<br/><i>update preferences</i>]
    remember --> E([END])
```

The live diagram is generated from the compiled graph at `GET /api/graph`. The workspace at `/app`
draws the same graph as SVG and lights up each node as the server reports it finished. A test
checks that the drawing names exactly the compiled graph's nodes and edges.

| Requirement | Where |
|---|---|
| `StateGraph` with typed state | [`briefhound/state.py`](briefhound/state.py) (`AgentState` TypedDict, reducers), [`briefhound/graph.py`](briefhound/graph.py) |
| `interrupt()` + `Command(resume=...)` | `clarify` and `review_plan` nodes in [`nodes.py`](briefhound/nodes.py); resumed by [`runner.py`](briefhound/runner.py) |
| Checkpointer | `SqliteSaver` on a Docker volume ([`runtime.py`](briefhound/runtime.py)); a paused run survives a restart |
| Conditional edge: clarify or skip | `route_after_intake` |
| Conditional edge: plan approval or straight to search | `route_after_plan` (opt-in per run, first plan only); it also skips to `compute_metrics` when a broadened plan would only repeat an earlier search |
| Conditional edge: enough postings or fetch again | `route_after_fetch`, max 2 retries, each retry broader |
| Jobs API as a `@tool` bound to the model | `search_jobs` in [`jobs/tools.py`](briefhound/jobs/tools.py), bound with `bind_tools` in the `fetch` node |
| Pydantic structured output | every model call goes through `with_structured_output` ([`llm.py`](briefhound/llm.py)); final output is `MarketBrief` ([`schemas.py`](briefhound/schemas.py)) |
| Batching above 200 postings | `Send` fan-out in batches of 50, merged exactly ([`skills.py`](briefhound/skills.py)) |
| Web UI that handles the pause | [`frontend/`](frontend/) + [`web.py`](briefhound/web.py) |
| Fallback model on malformed output | `LLMRouter`: repair-retry, then next model in `LLM_MODELS` |
| Long-term memory (stretch) | LangGraph `SqliteStore`: currency, work mode, country and recent searches per user |

### Human in the loop

- `intake` returns a structured `IntakeAssessment`: the parsed request, whether it is clear enough
  to search, and the questions to ask. The edge after it decides between `clarify` and `plan`.
- `clarify` calls `interrupt()` with the questions. The graph stops and the checkpointer stores the
  state. The web app shows the questions with suggested answers. The CLI prompts or reads `--answer`.
- The answer comes back as `Command(resume=answer)` on the same `thread_id`. It can be text, a list
  aligned with the questions, or a question-to-answer map. `intake` runs again with the answer.
- Vague answers ("not sure", "any", blank) are recorded rather than re-asked. After two rounds the
  agent goes ahead with sensible defaults and lists every assumption in the run notes, so it can't
  loop forever.
- **Plan approval (optional).** A run started with `review_plan: true` pauses once more, after the
  first `plan`, with `{"kind": "plan_review", "plan": {...}}`. Nothing has been fetched yet.
  - Resume with `true` or `"approve"` to run the plan as proposed.
  - Or resume with the fields to change, for example
    `{"title_variants": [...], "exclude_terms": ["dental"], "location": "", "max_days_old": 14}`. Edits go through the same
    `SearchPlan` validators as model output (dedupe, clamping). An edit that fails validation is
    ignored, and the run notes say so.
  - Broadened retries do not ask again, so a run pauses for its plan at most once.
  - The outcome ("approved as proposed", or the list of changes) is recorded in the run notes and
    the Markdown brief.
  - The workspace has a switch for this, on by default. The CLI uses `--review-plan`, and
    `--plan-answer` to script the reply.
- Every interrupt payload has a `kind` (`clarify` or `plan_review`), so a client knows which form
  to show.

### Where the numbers come from

The model writes the words and Python computes the numbers.

1. **Fetch:** the model plans title variants and calls `search_jobs`. The tool tries providers in
   order (`JOBS_PROVIDERS`), caches every response in SQLite and enforces a per-run API call
   budget.
2. **Clean:** postings are deduplicated (normalised title, company without suffixes, city; the
   richest copy is kept). A posting counts as relevant if its title contains at least two-thirds of
   the core words of a planned title and none of the plan's `exclude_terms`.
   - The planner names words that mark a different job sharing the role's main word ("veterinary"
     and "dental" for Registered Nurse). The user can edit them at the plan pause.
   - Exclusions that share a word with the role, or that are only seniority words ("principal"),
     are ignored. The brief says how many postings were left out and why.
3. **Metrics:** pure Python.
   - Salaries are annualised from the hour, month or year figure and converted to one currency
     (Frankfurter rates, with a static fallback).
   - Provider *estimates* are excluded, and so are implausible values.
   - Quartiles are computed over disclosed pay only.
   - Recency buckets, employer counts and concentration are also computed here.
4. **Skills:** batches of 50 are sent to the model in parallel. Its extraction is merged with a
   keyword matcher, aliases are canonicalised (`Postgres` → `PostgreSQL`) and each skill is counted
   once per posting.
5. **Brief:** the model sees an evidence table (key, value, postings behind it) and writes
   insights that cite evidence keys.
   - Confidence is computed from those keys, not chosen by the model.
   - Any insight that quotes a number not in the evidence is dropped.
   - If every model is down, a deterministic template writes the brief instead.
6. **Traceability:** while computing the metrics, `index_postings` records which postings each
   figure counted, using the same rules: the 7-day window, disclosed pay and the top-5 employers.
   It also records which postings name each skill.
   - Every row of the evidence table carries those posting ids. The ids are never sent to the
     model.
   - The brief stores the table as `evidence_table`. Each insight lists `posting_ids`, and the
     posting list (`evidence`) includes posted dates and annualised disclosed pay.
   - In the UI, an insight opens the postings behind it, with one tab per figure it cites. The
     pay rows show each posting's salary.

### Confidence and outlook

| Tag | Rule | Why |
|---|---|---|
| **High** | backed by ≥ 25 postings | A median or share over 25+ postings rarely moves much when a few postings are added or removed |
| **Medium** | 10–24 postings | Directionally useful, but a handful of postings can swing it |
| **Low** | < 10 postings | Shown so the user knows it was seen, flagged as anecdotal |

An insight's support is the *smallest* count among the evidence it cites. For example, a pay insight
is limited by the number of postings that disclose pay, not by all postings. Thresholds are
configurable (`CONFIDENCE_HIGH_MIN`, `CONFIDENCE_MEDIUM_MIN`).

Hiring outlook comes from a transparent heuristic that is given to the model as a signal. The model
may override it, but only with a reason drawn from the evidence. "Demand" is the job board's total
scaled by the share of fetched postings that were relevant, so a board total for loosely matching
jobs does not count as demand for this one.

- **Hard to fill:** demand of at least 1,000 and at least 40% posted in the last 7 days.
- **Competitive:** demand of at least 150, or at least 25 distinct employers hiring.
- **Favourable:** otherwise.
- **Thin evidence (fewer than 10 relevant postings after broadening):** the rule sets *Hard to
  fill* and the model cannot override it. A role this rarely advertised is a specialised profile,
  and the reason says plainly that the call is low-confidence.

Recommendations follow the same evidence rules. The suggested title must name the requested job; a
common but different title in the data ("Nurse Case Manager" for "Registered Nurse") is replaced
with the requested one. Lead skills are only recommended when at least 5 postings name skills;
otherwise the brief says why not.

### Failure handling

| Failure | Behaviour |
|---|---|
| Model returns malformed JSON | Retry once with a repair hint, then the next model in `LLM_MODELS` |
| Model 429 / 503 / 504 / timeout / bad key | Skip straight to the next model |
| Every model down | Rule-based intake, direct search, template brief; the run notes say so |
| Model never calls the tool | The `fetch` node searches directly with the planned queries |
| Jobs API error, rate limit or empty result | Retries with backoff, then the next provider; errors never echo keys or URLs |
| Too few relevant postings | Up to 2 broader retries (wider date range, more titles, then country-wide), then a brief with low-confidence tags, a thin-evidence outlook and a caveat |
| A retry that would repeat an earlier search | Skipped: `plan` goes straight to `compute_metrics` and the brief says broadening stopped |
| Zero relevant postings | A no-data brief written without the model: it says what was searched and returned, with no "0 of 0" figures |
| Other jobs that share a word with the role | Removed by the plan's `exclude_terms`; counted in a caveat |
| More relevant postings than `MAX_POSTINGS` (400) | The first 400 are analysed and the brief says so |
| Vague answers to questions | Recorded as assumptions; never loops |
| Browser disconnects mid-run | The run finishes on the server; the page recovers it from the checkpoint |
| Concurrent CLI and server | WAL mode SQLite with busy timeouts |

---

## Using the API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/runs` | Start a run: `{"request": "...", "user_id": "...", "review_plan": false}`. Streams SSE events: `started`, `step` (a graph node finished), `progress`, `interrupt`, `complete`, `error` |
| `POST` | `/api/runs/{id}/resume` | Answer the pause: `{"answer": "..." \| [...] \| {...}}` for questions, `true` or the edited plan fields for a plan review. Streams the rest of the run |
| `GET` | `/api/runs?user_id=...` | This user's recent runs, newest first (the history on `/briefs`) |
| `GET` | `/api/runs/{id}` | Snapshot: `awaiting_input`, `running`, `complete` or `incomplete` |
| `GET` | `/api/runs/{id}/brief.json`, `/brief.md` | Download the brief |
| `GET`, `DELETE` | `/api/preferences/{user_id}` | See or forget remembered preferences |
| `GET` | `/api/samples`, `/api/samples/{name}` | Saved sample briefs |
| `GET` | `/api/health`, `/api/config`, `/api/graph` | Health, public settings, Mermaid diagram |

```bash
curl -N -X POST localhost:8000/api/runs -H "Content-Type: application/json" \
     -d '{"request": "Engineer, Texas"}'
# ... event: interrupt  data: {"thread_id": "abc…", "questions": [...]}
curl -N -X POST localhost:8000/api/runs/abc…/resume -H "Content-Type: application/json" \
     -d '{"answer": "Software engineer, Austin"}'
```

## Configuration

All settings come from environment variables (`.env`). See [`.env.example`](.env.example).

| Variable | Default | Notes |
|---|---|---|
| `GOOGLE_API_KEY`, `GROQ_API_KEY` | – | At least one |
| `LLM_MODELS` | `google:gemini-3.5-flash-lite,groq:openai/gpt-oss-120b,google:gemini-3.5-flash` | Ordered fallback chain |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY`, `JOOBLE_API_KEY` | – | At least one provider |
| `JOBS_PROVIDERS` | `adzuna,jooble` | Provider order |
| `MAX_API_CALLS_PER_RUN` | 10 | Protects free quotas |
| `CACHE_TTL_HOURS` | 72 | Response cache lifetime |
| `MAX_CLARIFY_ROUNDS` / `MAX_SEARCH_RETRIES` | 2 / 2 | Loop caps |
| `MIN_RELEVANT_POSTINGS` | 10 | Below this, fetch again; still below after retries means thin evidence |
| `MAX_POSTINGS` | 400 | Most relevant postings analysed in one run |
| `ANALYSIS_BATCH_SIZE` | 50 | Postings per parallel batch |
| `RATE_LIMIT_RUNS_PER_MINUTE` | 6 | Per client IP |
| `PORT` | 8000 | For hosts that set it |

## Project layout

```
briefhound/
  graph.py        StateGraph wiring and conditional edges
  nodes.py        node functions (recall, intake, clarify, plan, fetch, metrics, batches, brief, remember)
  state.py        typed graph state and reducers
  schemas.py      Pydantic models: lenient for model output, strict for the final brief
  llm.py          model fallback router
  prompts.py      system prompts and message builders
  analytics.py    dedupe, relevance, salary, recency, employer metrics
  skills.py       skill aliases, keyword matcher, exact merge
  briefing.py     evidence table, confidence, number checking, outlook signal, brief assembly
  report.py       Markdown rendering
  runtime.py      SQLite checkpointer + store, dependency wiring
  runner.py       UI-agnostic event stream used by the CLI and web app
  web.py          FastAPI app, SSE, security headers
  cli.py          command line interface
  jobs/           providers (Adzuna, Jooble), HTTP retries, cache, salary parsing, FX, the @tool
frontend/         static site, no build step:
                    index.html  product site        (landing.js)
                    app.html    workspace + graph   (app.js, graph.js)
                    briefs.html briefs + history    (briefs.js, brief.js)
                  shared core.js / motion.js, CSS, SVGs, photos, vendor/gsap (self-hosted)
samples/          the two required sample runs
tests/            146 tests; fake models and providers, no keys or network needed
```

## Tests

```bash
docker compose exec app pytest -q
```

The suite runs offline with fake models and providers. It covers:

- the clear path, and an ambiguous request paused and resumed;
- resuming after a process restart from SQLite;
- vague answers;
- niche roles that trigger broadening;
- 250 postings across parallel batches;
- messy salary formats and currencies;
- provider fallback, all providers down, and all models down;
- hallucinated numbers being dropped;
- plan approval: pause once, apply edits through the validators, never re-ask on broadened retries;
- every insight linking to exactly the postings its figures count;
- output quality found in live runs: exclusions for other jobs, the title and lead-skills rules,
  the no-data brief, the thin-evidence outlook, stopping a repeated retry and stating the analysis
  limit;
- long-term memory;
- the SSE API, and two processes sharing one SQLite store;
- the frontend:
  - the workspace's graph drawing matches the compiled graph;
  - every number on the landing page matches the samples.

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs ruff, the tests and a Docker build
with a health check.

## Limitations

- **Short descriptions.** Adzuna and Jooble return snippets of about 500 characters, not full job
  descriptions. Skills are therefore undercounted. Skill shares are measured over postings that
  name at least one skill, and the brief says so.
- **Demand, not supply.** Postings show employer demand. They say nothing about how many
  candidates exist, so the outlook is a demand-side signal.
- **Pay disclosure is uneven.** Many markets (India especially) rarely publish salaries. Provider
  estimates are excluded on purpose, so pay can rest on a small sample. The confidence tag reflects
  that.
- **Jooble** has no country parameter and is noisy outside the US. It is the fallback, not the
  primary provider.
- **Free tiers.** Model capacity varies by hour, and Adzuna's free plan has small daily limits. The
  cache, the call budget and the model fallback chain exist for this reason.
- **Relevance is word-based.** A posting is kept when its title shares the planned titles' core
  words and has none of the plan's exclusions. The exclusions come from the model, so they can miss
  a different job or, rarely, drop a valid one. Both are visible: the brief counts what was left
  out, and the user can edit the list at the plan pause.
- **The thin-evidence outlook is a judgement.** With fewer than 10 matching postings, "Hard to fill"
  rests on the idea that rarely advertised roles have small talent pools, not on measured supply.

## Security

- Keys live only in `.env`, which is excluded from git and from the Docker image. They are held as
  `SecretStr` and never logged or put in error messages.
- The container runs as a non-root user.
- The web app sends a strict Content-Security-Policy (no inline scripts or styles) and other
  security headers. All job-board text is inserted into the page as text, never as HTML.
- Inputs are validated. Run starts are rate-limited per client.

## Credits

The four photos in `frontend/assets/photos/` were found through the [Openverse](https://openverse.org)
API and come from StockSnap under CC0 (no attribution required; credited anyway):

| File | Photo | By |
|---|---|---|
| `recruiters.webp` | [Man-Meeting Laptop](https://stocksnap.io/photo/man-meeting-laptop-LSEX2DCZE4) | LinkedIn Sales Navigator |
| `hiring-managers.webp` | [Flowchart Whiteboard](https://stocksnap.io/photo/flowchart-whiteboard-CDC8HFPYWR) | Startup Stock Photos |
| `workforce-planning.webp` | [Team Meeting](https://stocksnap.io/photo/team-meeting-JBW2PXDOL6) | Startup Stock Photos |
| `city-dusk.webp` | [City Skyline](https://stocksnap.io/photo/city-skyline-HVKT6YLKOJ) | Matt Bango |

Animations use [GSAP](https://gsap.com) 3.15.1 with ScrollTrigger, self-hosted in
`frontend/assets/vendor/gsap/` under GreenSock's standard no-charge licence (free, including
commercial use). Scrolling stays native. Visitors who ask for reduced motion (for example Windows
"Animation effects" off) get plain fades with no movement, and the page works the same if the
library fails to load.
