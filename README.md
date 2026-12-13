# BriefHound

**Evidence-backed talent market briefs, sniffed out from real job postings.**

BriefHound is a human-in-the-loop talent market agent built on LangGraph and LangChain. You give it
a hiring request such as *"Data Analyst, Bangalore"*. It asks one to three clarifying questions if
the request is vague, pulls live postings from job boards through tool calls, and returns a
client-ready brief in JSON and Markdown. The brief covers demand, pay, skills and hiring outlook,
and every insight carries a confidence tag and the number of postings behind it.

- **Web app:** a landing page with a live "scout" widget that streams progress and pauses for your
  answers. Finished briefs open on **Your briefs** (`/briefs`), with charts, downloads and a
  history of your searches. Open http://localhost:8000 after starting the app.
- **CLI:** `python cli.py "Data Analyst, Bangalore"`.
- **API:** a FastAPI backend with Server-Sent Events. OpenAPI docs are at `/api/docs`.

Sample output for the two required requests is in [`samples/`](samples/):

| Sample | What happened | Result |
|---|---|---|
| [`clear-data-analyst-bangalore`](samples/clear-data-analyst-bangalore/brief.md) | Clear request, no questions | 74 relevant postings, median INR 15.25 lakh/yr, *Competitive* |
| [`ambiguous-engineer-texas`](samples/ambiguous-engineer-texas/brief.md) | Asked 2 questions (which engineer, which city), answered "Software engineer, based in Austin" | 91 relevant postings of ~1,030, median USD 153k/yr, *Hard to fill* |

Each sample folder has `brief.json`, `brief.md` and `interaction.json` (the questions, the answer
and the progress log).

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
    plan --> fetch[fetch<br/><i>model calls search_jobs tool</i>]
    fetch -- "< 10 relevant and retries left" --> plan
    fetch -- enough, or 2 retries used --> metrics[compute_metrics<br/><i>pure Python</i>]
    metrics -- Send per batch of 50 --> batch[analyze_batch ×N<br/><i>skill extraction, in parallel</i>]
    batch --> merge[merge_skills]
    metrics -- no postings --> merge
    merge --> brief[write_brief<br/><i>narrative from evidence table</i>]
    brief --> remember[remember<br/><i>update preferences</i>]
    remember --> E([END])
```

The live diagram is generated from the compiled graph at `GET /api/graph`.

| Requirement | Where |
|---|---|
| `StateGraph` with typed state | [`briefhound/state.py`](briefhound/state.py) (`AgentState` TypedDict, reducers), [`briefhound/graph.py`](briefhound/graph.py) |
| `interrupt()` + `Command(resume=...)` | `clarify` node in [`nodes.py`](briefhound/nodes.py); resumed by [`runner.py`](briefhound/runner.py) |
| Checkpointer | `SqliteSaver` on a Docker volume ([`runtime.py`](briefhound/runtime.py)); a paused run survives a restart |
| Conditional edge: clarify or skip | `route_after_intake` |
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

### Where the numbers come from

The model writes the words and Python computes the numbers.

1. **Fetch:** the model plans title variants and calls `search_jobs`. The tool tries providers in
   order (`JOBS_PROVIDERS`), caches every response in SQLite and enforces a per-run API call
   budget.
2. **Clean:** postings are deduplicated (normalised title, company without suffixes, city; the
   richest copy is kept). A posting counts as relevant if its title contains at least two-thirds of
   the core words of a planned title.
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
may override it, but only with a reason drawn from the evidence:

- **Hard to fill:** at least 1,000 matching postings on the board and at least 40% posted in the
  last 7 days.
- **Competitive:** at least 150 matching postings, or at least 25 distinct employers hiring.
- **Favourable:** otherwise.

### Failure handling

| Failure | Behaviour |
|---|---|
| Model returns malformed JSON | Retry once with a repair hint, then the next model in `LLM_MODELS` |
| Model 429 / 503 / 504 / timeout / bad key | Skip straight to the next model |
| Every model down | Rule-based intake, direct search, template brief; the run notes say so |
| Model never calls the tool | The `fetch` node searches directly with the planned queries |
| Jobs API error, rate limit or empty result | Retries with backoff, then the next provider; errors never echo keys or URLs |
| Too few relevant postings | Up to 2 broader retries (wider date range, more titles, then country-wide), then a brief with low-confidence tags and a caveat |
| Zero postings | An honest "no data" brief instead of a crash |
| Vague answers to questions | Recorded as assumptions; never loops |
| Browser disconnects mid-run | The run finishes on the server; the page recovers it from the checkpoint |
| Concurrent CLI and server | WAL mode SQLite with busy timeouts |

---

## Using the API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/runs` | Start a run: `{"request": "...", "user_id": "..."}`. Streams SSE events: `started`, `progress`, `interrupt`, `complete`, `error` |
| `POST` | `/api/runs/{id}/resume` | Answer the questions: `{"answer": "..." \| [...] \| {...}}`. Streams the rest of the run |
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
| `MIN_RELEVANT_POSTINGS` | 10 | Below this, fetch again |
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
frontend/         static site: index.html (landing + scout), briefs.html (brief + history),
                  ES modules core.js / brief.js / app.js / briefs.js / motion.js, CSS, SVGs, photos,
                  vendor/gsap (self-hosted animation library); no build step
samples/          the two required sample runs
tests/            121 tests; fake models and providers, no keys or network needed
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
- long-term memory;
- the SSE API, and two processes sharing one SQLite store.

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
