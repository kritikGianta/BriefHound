"""Terminal runner.

python cli.py "Data Analyst, Bangalore"
python cli.py "Engineer, Texas" --answer "Software engineer, Austin" --save-sample ambiguous
"""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from briefhound.config import get_settings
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
    parser.add_argument("--user", default="cli-user", help="User id for remembered preferences")
    parser.add_argument("--quiet", action="store_true", help="Only print the final brief")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging("ERROR" if args.quiet else "WARNING")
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

    thread_id, events = runner.start(request, args.user)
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
        answer = _ask(pending["questions"], pending["round"], pending["max_rounds"], queued)
        interaction["clarifications"].append({"questions": pending["questions"], "answer": answer})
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
