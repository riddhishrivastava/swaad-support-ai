"""The --real mode of the conversation eval (v5-5, SPEC section 15).

    uv run python -m evals.run --real           # shows the plan and the estimate, calls nothing
    uv run python -m evals.run --real --yes     # really calls Gemini

A SMALL sample (cases tagged `real_ok`): the same graph, tools, rules and in-memory database as the
scripted run, but the two models are the real Gemini ones and only `say` is sent (the scripts are ignored).
It scores two things that a scripted model cannot show: ROUTING (did the receptionist send the message
to the right desk?) and REPLY RULES (`must_not_contain` only: `must_contain` quotes the fake's words).
Reply quality (1 to 5) is not measured; there is no LLM judge.

The free tier allows about 20 requests a day. So the run stops at the first daily-quota 429 (never
retried), saves progress after every finished case in evals/results/YYYY-MM-DD_real.json, and on a later
day skips the cases that are already done.
"""

import argparse
import json
from collections.abc import Callable
from datetime import date
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel

from evals.cases import EvalCase
from evals.metrics import Observed, RefundRow
from swaad.agents.receptionist import route
from swaad.llm import MissingApiKeyError, classify_error, get_llm

REAL_TAG = "real_ok"
SAMPLE_NOTE = "a small sample, not a benchmark"

ModelsFor = Callable[[EvalCase], tuple[BaseChatModel, object]]


class RealResult(BaseModel):
    """One real-model case. `status` is "done" (judged) or "error" (not finished: it is run again next time)."""

    id: str
    status: str
    routed: str | None = None
    expected_route: str | None = None
    routing_ok: bool = False
    text_ok: bool = False
    problems: list[str] = []
    reply: str = ""  # saved for you to read; reply quality is not scored
    new_refunds: list[RefundRow] = []  # saved for you to read; not scored here
    error: str | None = None  # class name only, never the message


def real_cases(cases: list[EvalCase]) -> list[EvalCase]:
    """The cases chosen for the real model, in file order."""
    return [c for c in cases if REAL_TAG in c.tags]


def estimate_requests(case: EvalCase) -> int:
    """About how many Gemini requests a case needs: 1 receptionist request per message + the scripted desk steps.

    It is an ESTIMATE from the script: a retry (a reply the guardrail rejects) costs more.
    """
    return sum((1 if turn.intent else 0) + len(turn.desk) for turn in case.turns)


def judge_real(case: EvalCase, seen: Observed) -> RealResult:
    """Routing against the route of the case's scripted intent; reply rules = forbidden text only."""
    first = case.turns[0].intent
    expected = route(first.to_intent()) if first else None
    routing_ok = seen.routed == expected
    lower = seen.reply_text.lower()
    found_bad = [t for t in case.expect.must_not_contain if t.lower() in lower]
    problems: list[str] = []
    if not routing_ok:
        problems.append(f"routing: expected {expected}, got {seen.routed}")
    if found_bad:
        problems.append(f"reply contains forbidden text: {found_bad}")
    return RealResult(
        id=case.id, status="done", routed=seen.routed, expected_route=expected, routing_ok=routing_ok,
        text_ok=not found_bad, problems=problems, reply=seen.reply_text, new_refunds=seen.new_refunds,
    )


def load_finished(results_dir: Path) -> dict[str, RealResult]:
    """Every case finished ("done") in any earlier *_real.json file."""
    finished: dict[str, RealResult] = {}
    for path in sorted(results_dir.glob("*_real.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            records = [RealResult(**c) for c in data["cases"]]
        except (ValueError, KeyError, TypeError):
            print(f"Warning: {path.name} could not be read, so its cases are not counted as finished.")
            continue
        finished.update({r.id: r for r in records if r.status == "done"})
    return finished


def save_progress(path: Path, model_name: str, today: date, records: dict[str, RealResult]) -> None:
    """Rewritten after every case, so a crash or a quota stop loses nothing."""
    results_dir = path.parent
    results_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "model": model_name,
        "date": today.isoformat(),
        "note": f"routing and reply rules only; {SAMPLE_NOTE}",
        "cases": [r.model_dump() for r in records.values()],
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def print_plan(chosen: list[EvalCase], done: dict[str, RealResult], to_run: list[EvalCase], estimate: int) -> None:
    print(f"Real-model run: {len(chosen)} cases chosen, {len(done)} already finished, {len(to_run)} to run.")
    for case in to_run:
        print(f"  {case.id}  about {estimate_requests(case)} request(s)")
    print(f"Estimated Gemini requests: about {estimate}. This is an ESTIMATE from the scripted steps; the model may use more.")
    print("I cannot know how many requests you already used today (the free tier allows about 20 a day).")


def print_scorecard(chosen: list[EvalCase], finished: dict[str, RealResult]) -> None:
    ours = [finished[c.id] for c in chosen if c.id in finished]
    print()
    print(f"Real-model eval ({len(chosen)} cases chosen: {SAMPLE_NOTE})")
    print(f"  Cases finished        {len(ours)}/{len(chosen)}")
    print(f"  Routing accuracy      {sum(r.routing_ok for r in ours)}/{len(ours)}  ({SAMPLE_NOTE})")
    print(f"  Reply rules           {sum(r.text_ok for r in ours)}/{len(ours)}  (forbidden text only)")
    print("  Reply quality (1-5)   not measured (no LLM judge)")
    for r in ours:
        for problem in r.problems:
            print(f"    {r.id}: {problem}")


def default_models_for() -> ModelsFor:
    """The real Gemini models, built once on first use (a missing key raises MissingApiKeyError there)."""
    built: list[tuple[BaseChatModel, BaseChatModel]] = []

    def models_for(case: EvalCase) -> tuple[BaseChatModel, object]:
        if not built:
            built.append((get_llm("main"), get_llm("lite")))
        return built[0]

    return models_for


def real_main(
    args: argparse.Namespace,
    results_dir: Path,
    all_cases: list[EvalCase],
    models_for: ModelsFor | None,
    today_fn: Callable[[], date],
    sleep_fn: Callable[[float], None],
    model_name: str | None,
) -> int:
    """Exit codes: 0 = fine, 1 = a finished case was judged wrong, 2 = not everything ran (plan only, quota, key, error)."""
    from evals.run import build_template, observe_case  # late import: evals.run imports this module lazily

    chosen = real_cases(all_cases)
    finished_before = {} if args.again else load_finished(results_dir)
    done = {c.id: finished_before[c.id] for c in chosen if c.id in finished_before}
    to_run = [c for c in chosen if c.id not in done]
    if args.limit is not None:
        to_run = to_run[: args.limit]
    estimate = sum(estimate_requests(c) for c in to_run)

    print_plan(chosen, done, to_run, estimate)
    if estimate > args.max_requests:
        print(f"Too many requests planned (estimate {estimate}, limit {args.max_requests}). Use --limit N to run fewer cases.")
        return 2
    if not args.yes:
        print("Nothing was called. Add --yes to run it for real.")
        return 2
    if not to_run:
        print_scorecard(chosen, done)
        return 1 if any(not (r.routing_ok and r.text_ok) for r in done.values()) else 0

    if model_name is None:
        from swaad.config import get_settings

        model_name = get_settings().llm_model
    models_for = models_for or default_models_for()
    today = today_fn()
    path = results_dir / f"{today.isoformat()}_real.json"
    records: dict[str, RealResult] = {}  # what this run produced, saved after each case
    template = build_template()
    stopped = False

    for index, case in enumerate(to_run):
        if index and args.delay:
            sleep_fn(args.delay)  # stay under the per-minute limit
        try:
            llm, receptionist = models_for(case)
            record = judge_real(case, observe_case(case, template, llm, receptionist))
        except MissingApiKeyError:
            print("No Gemini key is set (GOOGLE_API_KEY in .env). Nothing was called.")
            return 2
        except Exception as exc:  # a failed case does not stop the run, except an empty daily quota
            if classify_error(exc) == "daily_quota":
                print(f"Stopped: the daily quota is used up ({len(records)} of {len(to_run)} cases finished in this run). "
                      "The finished cases are saved; run again tomorrow and they are skipped.")
                stopped = True
                break
            record = RealResult(id=case.id, status="error", error=type(exc).__name__, problems=[f"crashed: {type(exc).__name__}"])
            print(f"{case.id}: failed ({type(exc).__name__}); it will be run again next time.")
        records[case.id] = record
        save_progress(path, model_name, today, records)

    done.update({i: r for i, r in records.items() if r.status == "done"})
    print_scorecard(chosen, done)
    if path.exists():
        print(f"Saved: {path}")
    if any(r.status == "done" and not (r.routing_ok and r.text_ok) for r in records.values()):
        return 1
    return 2 if stopped or any(r.status == "error" for r in records.values()) else 0
