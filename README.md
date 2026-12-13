# BriefHound

Evidence-backed talent market briefs, sniffed out from real job postings.

BriefHound is a human-in-the-loop agent built with LangGraph and LangChain. It takes a hiring
request, asks clarifying questions when needed, gathers real postings through tool calls, and
produces a structured market brief (JSON and Markdown) covering demand, compensation, skills and
hiring outlook.

> Work in progress. Full documentation lands with the final phase.

## Quickstart (Docker)

Requirements: Docker Desktop.

```bash
git clone https://github.com/kritikGianta/BriefHound.git
cd BriefHound
cp .env.example .env        # Windows PowerShell: Copy-Item .env.example .env
docker compose up --build -d
```

Open http://localhost:8501.

Useful commands:

```bash
docker compose exec app pytest        # run tests
docker compose exec app ruff check .  # lint
docker compose logs -f app            # follow logs
docker compose down                   # stop (cache and memory persist in the volume)
```
