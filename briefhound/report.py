"""Render a MarketBrief as Markdown a CSM can paste into an email or doc."""

from briefhound.briefing import money, pct
from briefhound.schemas import MarketBrief

_BADGE = {"High": "**High**", "Medium": "Medium", "Low": "_Low_"}


def render_markdown(brief: MarketBrief) -> str:
    m = brief.metrics
    s = m.salary
    rec = brief.recommendations
    notes = brief.run_notes
    ccy = s.currency or "USD"
    lines = [
        f"# Talent Market Brief: {brief.role} · {brief.location}",
        "",
        f"_Generated {brief.generated_at:%d %b %Y %H:%M} UTC from {m.relevant_postings} relevant "
        f"job postings._",
        "",
        f"**Hiring outlook: {brief.hiring_outlook}** — {brief.outlook_reason}",
        "",
        "## Summary",
        "",
        brief.summary,
        "",
        "## Key insights",
        "",
        "| Confidence | Finding | Postings |",
        "|---|---|---|",
    ]
    for insight in brief.insights:
        finding = insight.finding.replace("|", "\\|")
        lines.append(
            f"| {_BADGE[insight.confidence]} | {finding} | {insight.supporting_postings} |"
        )
    if not brief.insights:
        lines.append("| _Low_ | Not enough evidence to state findings. | 0 |")

    lines += [
        "",
        "## Recommendations",
        "",
        f"- **Job title:** {rec.job_title} — {rec.title_rationale}",
    ]
    if rec.salary_band:
        band = rec.salary_band
        lines.append(
            f"- **Salary band:** {money(band.low, band.currency)} – {money(band.high, band.currency)}"
            f" per year ({band.basis.lower()})"
        )
    else:
        lines.append("- **Salary band:** not recommended — too few postings disclose pay.")
    lead = ", ".join(rec.lead_skills) or rec.lead_skills_note or "n/a"
    lines.append(f"- **Lead the job description with:** {lead}")

    lines += ["", "## Market data", "", "### Demand", ""]
    if m.relevant_postings:
        board = f" (job board reports ~{m.total_available:,} matches)" if m.total_available else ""
    elif m.filtered_irrelevant:
        board = (
            f" (the job boards returned {m.filtered_irrelevant} postings for the searched titles, "
            "none with a matching title)"
        )
    else:
        board = ""
    lines.append(f"- Relevant postings analysed: **{m.relevant_postings}**{board}")
    r = m.recency
    dated = m.relevant_postings - r.unknown
    if dated:
        lines.append(
            f"- Posted in the last 7 days: {r.within_7_days} ({pct(r.within_7_days, dated)}); "
            f"last 30 days: {r.within_7_days + r.within_30_days} "
            f"({pct(r.within_7_days + r.within_30_days, dated)}) of {dated} dated postings"
        )
    if m.top_employers:
        lines.append(
            "- Top employers: " + ", ".join(f"{e.name} ({e.postings})" for e in m.top_employers[:8])
        )
        lines.append(
            f"- {m.distinct_employers} distinct employers; top 5 hold "
            f"{round(m.top5_employer_share * 100)}% of postings that name an employer"
        )

    lines += ["", "### Compensation", ""]
    if m.relevant_postings:
        lines.append(
            f"- Postings disclosing pay: {s.disclosed} of {m.relevant_postings} "
            f"({pct(s.disclosed, m.relevant_postings)})"
        )
    else:
        lines.append("- Not measured: no matching postings.")
    if s.median is not None:
        lines.append(f"- Median: **{money(s.median, ccy)}** per year")
        lines.append(f"- Middle 50%: {money(s.p25, ccy)} – {money(s.p75, ccy)} per year")
        lines.append(f"- Range: {money(s.minimum, ccy)} – {money(s.maximum, ccy)} per year")
    if s.estimates_excluded:
        lines.append(f"- {s.estimates_excluded} provider-estimated salaries excluded")

    lines += ["", "### Skills (counted once per posting)", ""]
    if brief.top_skills:
        lines.append(
            f"Shares are out of the {brief.postings_with_skills} of {m.relevant_postings} postings "
            "whose text names at least one specific skill."
        )
        lines += ["", "| Skill | Postings | Share |", "|---|---|---|"]
        lines += [
            f"| {k.skill} | {k.postings} | {round(k.share * 100)}% |" for k in brief.top_skills
        ]
    else:
        lines.append("No skills could be extracted.")

    lines += ["", "## Run notes", ""]
    if notes.clarifications:
        for i, round_ in enumerate(notes.clarifications, 1):
            lines.append(f"- **Clarification {i}:** {' / '.join(round_.questions)}")
            lines.append(f"  - Answer: {round_.answer}")
    else:
        lines.append("- No clarifying questions were needed.")
    if notes.plan_review:
        review = notes.plan_review
        if review.approved_as_proposed:
            lines.append("- Search plan: approved by the user as proposed.")
        else:
            lines.append("- Search plan: edited by the user before searching.")
            lines += [f"  - {change}" for change in review.changes]
        if review.note:
            lines.append(f"  - {review.note}")
    lines.append(
        f"- Searches run: {notes.search_attempts}"
        + (" (broadened after too few results)" if notes.broadened else "")
    )
    lines.append(
        f"- Postings fetched: {notes.postings_fetched}; analysed: {notes.postings_analysed}"
    )
    providers = ", ".join(p.capitalize() for p in notes.providers_used)
    lines.append(f"- Data providers: {providers or 'none'}")
    lines.append(f"- Models: {', '.join(notes.models_used) or 'none (rule-based fallback)'}")
    for assumption in notes.assumptions:
        lines.append(f"- Assumption: {assumption}")
    for caveat in notes.caveats:
        lines.append(f"- Caveat: {caveat}")

    if brief.evidence:
        lines += ["", "## Evidence (postings analysed)", ""]
        for ref in brief.evidence[:50]:
            title = ref.title.replace("[", "(").replace("]", ")")
            label = f"[{title}]({ref.url})" if ref.url else title
            lines.append(
                f"- {label} — {ref.company or 'Unnamed employer'}, {ref.location or 'n/a'}"
                f" ({ref.source})"
            )
        if len(brief.evidence) > 50:
            lines.append(f"- … and {len(brief.evidence) - 50} more in the JSON brief")
    return "\n".join(lines) + "\n"
