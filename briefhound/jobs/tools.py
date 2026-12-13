"""The jobs API exposed to the model as a LangChain tool.

The tool returns content_and_artifact: a one-line summary goes back to the model (keeping its
context small) while the full SearchOutcome travels as the ToolMessage artifact for the graph.
"""

from langchain_core.tools import BaseTool, tool
from pydantic import BaseModel, Field

from briefhound.jobs.countries import to_country_code
from briefhound.jobs.providers import SearchQuery
from briefhound.jobs.service import CallBudget, JobSearchService, SearchOutcome


class SearchJobsInput(BaseModel):
    title: str = Field(description="One job title to search for, e.g. 'Data Analyst'.")
    location: str = Field(
        default="",
        description="City or region, e.g. 'Bangalore' or 'Texas'. Empty string searches the "
        "whole country.",
    )
    country: str = Field(description="Country as an ISO 3166-1 alpha-2 code (e.g. 'in', 'us').")
    max_days_old: int = Field(default=30, description="Only postings newer than this (7-90).")
    max_results: int = Field(default=50, description="Postings to retrieve (10-200).")


def make_search_tool(service: JobSearchService, budget: CallBudget | None = None) -> BaseTool:
    @tool("search_jobs", args_schema=SearchJobsInput, response_format="content_and_artifact")
    def search_jobs(
        title: str,
        country: str,
        location: str = "",
        max_days_old: int = 30,
        max_results: int = 50,
    ) -> tuple[str, SearchOutcome]:
        """Search live job postings from public job boards. Call once per title variant.
        Results are de-duplicated by the agent, so overlapping searches are safe."""
        code = to_country_code(country) or "?"
        query = SearchQuery(
            title=title.strip()[:120],
            location=(location or "").strip()[:120],
            country=code,
            max_days_old=max(7, min(90, int(max_days_old))),
        )
        if code == "?":
            outcome = SearchOutcome(query=query, errors=[f"unknown country '{country}'"])
            return f"Unknown country '{country}'. Use an ISO code such as 'us' or 'in'.", outcome
        outcome = service.search(query, max(10, min(200, int(max_results))), budget)
        return outcome.summary(), outcome

    return search_jobs
