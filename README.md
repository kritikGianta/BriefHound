# BriefHound

**A talent market scout agent built with LangGraph and LangChain.**

**Live demo: https://briefhound-867x.onrender.com**. It runs on a free server that sleeps when
idle, so the first visit can take a minute to load. Search history resets when the server restarts.

You type a hiring request such as *"Data Analyst, Bangalore"*. BriefHound returns a short market
brief that a customer success manager could hand to a client:

- how many relevant jobs are open, and who is hiring;
- what the role pays (median and middle 50%);
- which skills employers ask for;
- how hard the role will be to fill.

If the request is vague (*"Engineer, Texas"*), the agent pauses and asks 1–3 questions first. It
can also pause so you approve or edit its search plan. It then fetches real postings from job
boards and writes the brief as JSON and Markdown. Every insight has a confidence tag and the
number of postings behind it, and every number traces back to real postings.

## Sample runs

The two runs the assessment asks for are in [`samples/`](samples/). Each folder has `brief.json`,
`brief.md` and `interaction.json`, which holds the questions asked and the answers given.

| Sample | What happened | Result |
|---|---|---|
| [Data Analyst, Bangalore](samples/clear-data-analyst-bangalore/brief.md) | Clear request, no questions | 76 relevant postings, median INR 15.25 lakh/yr, *Competitive* |
| [Engineer, Texas](samples/ambiguous-engineer-texas/brief.md) | Asked which engineer and which city; answer: "Software engineer, based in Austin" | 84 relevant postings, median USD 135k/yr, *Competitive* |

## Setup and run

You need **Docker Desktop**, one or more **model keys** ([Google AI Studio](https://aistudio.google.com/apikey)
and/or [Groq](https://console.groq.com/keys)) and one or more **job data keys** ([Adzuna](https://developer.adzuna.com/)
and/or [Jooble](https://jooble.org/api/about)).

```bash
git clone https://github.com/kritikGianta/BriefHound.git
cd BriefHound
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
# open .env and paste your keys
docker compose up --build -d
```

Open **http://localhost:8000**.

| Page | What it is for |
|---|---|
| `/` | Product site: what it does and the two samples |
| `/app` | The workspace: type a request, answer the questions, approve the plan and watch the graph run live |
| `/briefs` | Finished briefs with charts, downloads and your search history; click an insight to see its postings |
| `/api/docs` | API documentation |

**No keys yet?** The app still starts without a `.env` file. The pages and samples work, but
searching is switched off: the app shows which keys are missing and how to add them, and so does
the container log. Add the keys to `.env`, then run `docker compose up -d` again.

Useful commands:

| Task | Command |
|---|---|
| Run from the command line | `docker compose exec app python cli.py "Data Analyst, Bangalore"` |
| ...with plan approval | `docker compose exec app python cli.py "Data Analyst, Pune" --review-plan` |
| Run the tests | `docker compose exec app pytest` |
| View logs | `docker compose logs -f app` |
| Stop (saved data is kept) | `docker compose down` |

Without Docker (Python 3.12): `pip install -r requirements.txt`, set `DATA_DIR=./data` in `.env`,
then `uvicorn briefhound.web:app`.

## Architecture

The agent is one LangGraph `StateGraph`. Decisions are made by conditional edges in the graph, not
hidden inside the prompts.

```mermaid
flowchart TD
    S([START]) --> recall[recall<br/><i>load saved preferences</i>]
    recall --> intake[intake<br/><i>parse request: is it clear?</i>]
    intake -- unclear --> clarify[clarify<br/><b>pause:</b> 1-3 questions]
    clarify --> intake
    intake -- clear --> plan[plan<br/><i>titles, location, dates</i>]
    plan -- review on --> review[review_plan<br/><b>pause:</b> approve or edit]
    review --> fetch
    plan --> fetch[fetch<br/><i>model calls the search_jobs tool</i>]
    fetch -- "too few postings (max 2 retries)" --> plan
    fetch -- enough --> metrics[compute_metrics<br/><i>pay, demand, employers in Python</i>]
    metrics -- Send, batches of 50 --> batch[analyze_batch ×N<br/><i>skills, in parallel</i>]
    batch --> merge[merge_skills]
    merge --> brief[write_brief<br/><i>structured output</i>]
    brief --> remember[remember<br/><i>save preferences</i>]
    remember --> E([END])
```

**State** ([`state.py`](briefhound/state.py)) is a typed `AgentState`. Its main fields:

| Fields | Purpose |
|---|---|
| `request_text`, `request` | The request as typed, and the structured version (role, location, seniority, work mode, currency) |
| `is_clear`, `pending_questions`, `clarifications`, `assumptions` | Drive the clarify pause and record every question, answer and default |
| `search_plan`, `plan_review`, `search_attempts` | The current plan, what the user changed, and one entry per fetch |
| `postings` | Every unique posting fetched |
| `metrics`, `skills`, `posting_index` | The computed numbers, and which postings each number counts |
| `brief`, `brief_markdown`, `run_log` | The final output and the run notes |

**How the requirements map to the code:**

| Requirement | Where |
|---|---|
| `StateGraph` with typed state | [`graph.py`](briefhound/graph.py), [`state.py`](briefhound/state.py) |
| `interrupt()` and `Command(resume=...)` | `clarify` and `review_plan` in [`nodes.py`](briefhound/nodes.py); resumed in [`runner.py`](briefhound/runner.py) |
| Checkpointer | `SqliteSaver`, so a paused run survives a restart |
| Conditional edges | `route_after_intake` (clarify or skip), `route_after_fetch` (enough or fetch again), `route_after_plan` (plan approval) |
| Jobs API as a `@tool` bound to the model | `search_jobs` in [`jobs/tools.py`](briefhound/jobs/tools.py) |
| Pydantic structured output | every model call uses `with_structured_output`; the brief is `MarketBrief` in [`schemas.py`](briefhound/schemas.py) |
| Web UI that handles the pause | [`frontend/`](frontend/) and [`web.py`](briefhound/web.py) |
| Second pause: approve or edit the plan | `review_plan` node |
| Parallel batches with `Send` | `compute_metrics` → `analyze_batch` |
| Fallback model | A malformed answer gets one repair retry, then the next model (Gemini Flash-Lite → Groq gpt-oss-120b → Gemini Flash) |
| Long-term memory (stretch) | LangGraph `SqliteStore` remembers currency, work mode and country per user |

## How the numbers are kept honest

- **The model writes the words; Python computes the numbers.** Pay, demand, recency and employer
  counts are computed in code. Salaries are converted to one currency and one yearly figure, and
  provider estimates are left out.
- **Every number has its postings.** The brief includes an evidence table listing the posting ids
  behind each figure. Any insight that quotes a number not in that table is dropped.
- **Skills are counted once per posting**, and spelling variants are merged (`Postgres` →
  `PostgreSQL`).
- **Confidence tags** come from the number of postings behind an insight: **High** for 25 or
  more, **Medium** for 10–24, **Low** for fewer than 10. A pay insight counts only the postings
  that disclose pay.
- **Hiring outlook** starts from a simple rule: high and fresh demand means *Hard to fill*, many
  employers or postings means *Competitive*, anything else *Favourable*. The model may change it
  only with a reason drawn from the evidence. With fewer than 10 matching postings it is
  *Hard to fill (low confidence)*.

## Edge cases

| Case | What happens |
|---|---|
| More than 200 postings | Analysed in parallel batches of 50, then merged exactly |
| Niche role or small location | Up to 2 broader searches, then a brief that says the evidence is thin; with zero matches, a no-data brief instead of empty figures |
| Vague request or vague answer | Questions for up to 2 rounds, then sensible defaults listed in the run notes |
| Hourly, monthly or missing salaries | Converted to yearly; missing pay is reported as a share, not guessed |
| Job API errors, rate limits, timeouts | Retries, a response cache, then the second job board |
| Model errors or bad output | Repair retry, then the next model; if all are down, a template brief still uses the real numbers |
| Other jobs sharing the role's name (e.g. "veterinary nurse") | Left out of the counts, with a note in the brief |

## Tests

149 tests run offline with fake models and job boards, so no keys are needed:
`docker compose exec app pytest`. They cover the clear and ambiguous paths, pause and resume after
a restart, every edge case above, and the web API. CI runs the tests, lint and a Docker build.

## Known limitations

- **Short descriptions.** The job APIs return about 500 characters per posting, so skills are
  undercounted.
- **Demand, not supply.** Postings show how many employers are hiring, not how many candidates
  exist, so the outlook is a demand-side estimate.
- **Pay is often hidden.** Many markets, India especially, rarely publish salaries, so the pay
  figure can rest on a few postings. Its confidence tag shows this.
- **Relevance is based on job titles.** The list of titles to leave out comes from the model and can
  occasionally miss one or drop a valid one. The brief counts what was left out, and you can edit
  the list at the plan pause.
- **API limits.** Adzuna has small daily limits and model capacity varies. The cache, the per-run
  call budget and the model fallback exist for this reason.

## Project layout

```
briefhound/     the agent: graph, nodes, state, schemas, prompts, analytics, web app, CLI
  jobs/         job board clients (Adzuna, Jooble), the search_jobs tool, cache, salary parsing
frontend/       the web pages (plain HTML, CSS and JavaScript, no build step)
samples/        the two sample runs
tests/          offline test suite
render.yaml     Render settings for the live demo (not used by local runs)
WRITEUP.md      the one-page write-up
```

Settings such as the model order or retry limits are in [`.env.example`](.env.example). Keys stay
in `.env`, which git ignores.

