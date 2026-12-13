"""Terminal runner.

python cli.py "Data Analyst, Bangalore"
python cli.py "Engineer, Texas" --answer "Software engineer, Austin" --save-sample ambiguous
python cli.py "Data Analyst, Pune" --review-plan          # approve or edit the plan first
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from briefhound.config import SETUP_STEPS, get_settings
from briefhound.logging_setup import configure_logging
from briefhound.runner import AgentRunner
from briefhound.runtime import create_runtime

SAMPLES_DIR = Path("samples")


def _ask(questions: list[str], round_no: int, max_rounds: int, queued: list[str]) -> str:
    print(f"\nThe agent needs clarification (round {round_no} of {max_rounds}):")
    for i, question in enumerate(questions, 1):
        print(f"  {i}. {question}")
    if queued:
        answer = queued.pop(0)
        print(f"> {answer}")
        return answer
    if not sys.stdin.isatty():
        print("> (no answer available; continuing with defaults)")
        return "No preference"
    return input("> ").strip()


def _review_plan(plan: dict, scripted: str | None) -> str:
    where = plan.get("location") or f"all of {plan.get('country')}"
    print("\nProposed search plan:")
    print(f"  Titles:   {', '.join(plan['title_variants'])}")
    print(f"  Where:    {where}")
    print(f"  Posted:   last {plan['max_days_old']} days")
    print(f"  Leave out titles with: {', '.join(plan.get('exclude_terms') or []) or 'nothing'}")
    print(f"  Why:      {plan.get('rationale', '')}")
    print("Press Enter to approve, or type replacement titles separated by commas.")
    if scripted is not None:
        print(f"> {scripted}")
        return scripted
    if not sys.stdin.isatty():
        print("> (approved)")
        return "approve"
    return input("> ").strip() or "approve"


def save_sample(name: str, complete: dict, interaction: dict) -> Path:
    folder = SAMPLES_DIR / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "brief.json").write_text(
        json.dumps(complete["brief"], indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (folder / "brief.md").write_text(complete["markdown"], encoding="utf-8")
    (folder / "interaction.json").write_text(
        json.dumps(interaction, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return folder


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BriefHound talent market scout")
    parser.add_argument("request", nargs="?", help='Hiring request, e.g. "Data Analyst, Bangalore"')
    parser.add_argument(
        "--answer",
        action="append",
        default=[],
        help="Answer to a clarifying question (repeat for later rounds)",
    )
    parser.add_argument(
        "--save-sample", metavar="NAME", help="Save brief and interaction to samples/NAME"
    )
    parser.add_argument(
        "--review-plan",
        action="store_true",
        help="Pause after planning so you can approve or edit the search plan",
    )
    parser.add_argument(
        "--plan-answer",
        metavar="TEXT",
        help='Scripted reply at the plan pause: "approve" or comma-separated titles',
    )
    parser.add_argument("--user", default="cli-user", help="User id for remembered preferences")
    parser.add_argument("--quiet", action="store_true", help="Only print the final brief")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging("ERROR" if args.quiet else "WARNING")
    problems = settings.missing_keys()
    if problems:
        print("BriefHound cannot search yet: API keys are missing.", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        print(SETUP_STEPS, file=sys.stderr)
        return 2
    request = args.request or input("Hiring request: ").strip()
    if not request:
        parser.error("a hiring request is required")

    runtime = create_runtime(settings)
    runner = AgentRunner(runtime.graph, settings.analysis_concurrency)
    queued = list(args.answer)
    interaction = {
        "request": request,
        "started_at": datetime.now(UTC).isoformat(),
        "clarifications": [],
        "progress": [],
    }

    thread_id, events = runner.start(request, args.user, review_plan=args.review_plan)
    interaction["thread_id"] = thread_id
    complete = None
    while True:
        pending = None
        for event in events:
            if event["type"] == "progress":
                interaction["progress"].append(event["message"])
                if not args.quiet:
                    print(f"  [{event['node']}] {event['message']}")
            elif event["type"] == "interrupt":
                pending = event
            elif event["type"] == "complete":
                complete = event
            elif event["type"] == "error":
                print(f"Error: {event['message']}", file=sys.stderr)
                return 1
        if pending is None:
            break
        if pending.get("kind") == "plan_review":
            answer = _review_plan(pending["plan"], args.plan_answer)
            interaction["plan_review"] = {"plan": pending["plan"], "answer": answer}
        else:
            answer = _ask(pending["questions"], pending["round"], pending["max_rounds"], queued)
            interaction["clarifications"].append(
                {"questions": pending["questions"], "answer": answer}
            )
        events = runner.resume(thread_id, answer, args.user)

    if complete is None:
        print("The run ended without a brief.", file=sys.stderr)
        return 1
    print("\n" + complete["markdown"])
    if args.save_sample:
        interaction["finished_at"] = datetime.now(UTC).isoformat()
        folder = save_sample(args.save_sample, complete, interaction)
        print(f"Saved sample to {folder}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
