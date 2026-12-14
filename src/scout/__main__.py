"""Command line: python -m scout "Data Analyst, Bangalore" (docs/05-API-DESIGN.md section 6)."""

import argparse
import logging
import sys
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver

from scout.adzuna import AdzunaClient, make_search_tool
from scout.brief import to_markdown
from scout.config import ConfigError, load_settings
from scout.graph import build_graph
from scout.llm import build_llms
from scout.models import MarketBrief
from scout.nodes import Deps
from scout.outputs import save_run
from scout.runner import Runner


def build_runner(checkpointer=None, store=None) -> Runner:
    settings = load_settings()
    structured, fetch_llm_for = build_llms(settings)
    tool = make_search_tool(AdzunaClient(settings.adzuna_app_id, settings.adzuna_app_key.get_secret_value()))
    fetch = fetch_llm_for(tool)
    deps = Deps(structured=structured, fetch_llm=fetch.invoke, search_tool=tool, store=store)
    logging.basicConfig(level=settings.log_level)
    for noisy in ("httpx", "httpx2", "httpcore", "google_genai"):  # their INFO lines contain request URLs with keys
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return Runner(build_graph(deps, checkpointer or MemorySaver()))


def _ask(question: str, supplied: list[str]) -> str:
    if supplied:
        return supplied.pop(0)
    if not sys.stdin.isatty():  # never hang in a pipe or CI: no preference
        return ""
    return input(f"{question}\n> ")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scout", description="Write a hiring market brief.")
    parser.add_argument("request", help='e.g. "Data Analyst, Bangalore"')
    parser.add_argument("--out", default="runs", help="folder for brief.json / brief.md (default: runs)")
    parser.add_argument("--answer", action="append", default=[], help="answer to a question, in order; repeatable")
    parser.add_argument("--review-plan", action="store_true", help="show the search plan and ask before fetching")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args(argv)
    try:
        runner = build_runner()
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    supplied = list(args.answer)
    try:
        result = runner.start(args.request, debug=args.debug, review_plan=args.review_plan)
        while result.status in ("needs_input", "needs_approval"):
            if result.status == "needs_input":
                answers = [_ask(q, supplied) for q in result.questions]
                result = runner.resume(result.thread_id, answers, debug=args.debug)
            else:
                print(f"Search plan: {result.plan}")
                feedback = _ask("Press Enter to run it, or type a change.", supplied)
                result = runner.approve(result.thread_id, feedback, debug=args.debug)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
        return 130
    if result.status == "error":
        print(result.error, file=sys.stderr)
        return 2 if "keys were rejected" in result.error else 1
    postings = (result.state or {}).get("postings", [])
    folder = save_run(result.brief, postings, Path(args.out), args.request, result.thread_id)
    print(to_markdown(MarketBrief.model_validate(result.brief), postings))
    print(f"Saved to {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
