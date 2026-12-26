"""The --real mode of the eval (v5-5), tested with FAKE models only: no key, no network, no quota used."""

import json
from datetime import date
from pathlib import Path

import pytest

from evals.cases import CASES_FILE, EvalCase, load_cases
from evals.metrics import Observed
from evals.real import estimate_requests, judge_real, real_cases
from evals.run import main
from evals.scripted import ScriptedReceptionist, build_models
from swaad.llm import MissingApiKeyError
from tests.test_llm import DAILY_QUOTA_TEXT, fake_error

REAL_IDS = ["c001", "c003", "c006", "c007", "c029", "c030"]


class RaisingLite(ScriptedReceptionist):
    """A receptionist model whose request fails with the given error (like Gemini out of quota)."""

    def __init__(self, error: Exception) -> None:
        super().__init__([])
        self.error = error

    def with_structured_output(self, schema, *args, **kwargs):  # type: ignore[no-untyped-def]
        error = self.error

        class Runnable:
            def invoke(self, *a, **k):  # type: ignore[no-untyped-def]
                raise error

        return Runnable()


class Run:
    """Runs main(["--real", ...]) with fake models and a fake day, and remembers which cases were asked."""

    def __init__(self, tmp_path: Path, failing: dict[str, Exception] | None = None, wrong_route: set[str] | None = None) -> None:
        self.tmp_path = tmp_path
        self.failing = failing or {}
        self.wrong_route = wrong_route or set()
        self.asked: list[str] = []
        self.sleeps: list[float] = []

    def models_for(self, case: EvalCase):  # type: ignore[no-untyped-def]
        self.asked.append(case.id)
        llm, lite = build_models(case)
        if case.id in self.failing:
            return llm, RaisingLite(self.failing[case.id])
        if case.id in self.wrong_route:  # the "real" receptionist picks small talk whatever the customer says
            lite.intents = [i.model_copy(update={"category": "small_talk"}) for i in lite.intents]
        return llm, lite

    def __call__(self, *argv: str, day: str = "2026-12-26") -> int:
        self.asked = []
        return main(
            ["--real", *argv], results_dir=self.tmp_path, models_for=self.models_for,
            today_fn=lambda: date.fromisoformat(day), sleep_fn=self.sleeps.append, model_name="fake-model",
        )

    def file(self, day: str = "2026-12-26") -> dict:  # type: ignore[type-arg]
        return json.loads((self.tmp_path / f"{day}_real.json").read_text(encoding="utf-8"))


def test_the_real_set_is_5_to_8_single_turn_cases_without_attacks() -> None:
    chosen = real_cases(load_cases(CASES_FILE))
    assert 5 <= len(chosen) <= 8
    assert [c.id for c in chosen] == REAL_IDS
    assert all(len(c.turns) == 1 and "attack" not in c.tags for c in chosen)


def test_the_estimate_counts_one_receptionist_request_plus_the_scripted_desk_steps() -> None:
    by_id = {c.id: c for c in load_cases(CASES_FILE)}
    assert estimate_requests(by_id["c007"]) == 1  # a human request: receptionist only, fixed handoff text
    assert estimate_requests(by_id["c001"]) == 1 + 3  # receptionist + check + issue + reply


def test_without_yes_nothing_is_called_and_the_plan_says_it_is_an_estimate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = Run(tmp_path)
    run.models_for = lambda case: pytest.fail("no model may be built without --yes")  # type: ignore[method-assign, assignment]
    assert run() == 2
    out = capsys.readouterr().out.lower()
    assert "6 cases" in out and "estimate" in out
    assert "cannot know" in out and "already used today" in out
    assert "--yes" in out
    assert list(tmp_path.iterdir()) == []


def test_yes_runs_only_the_real_cases_and_writes_the_progress_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = Run(tmp_path)
    assert run("--yes") == 0
    assert run.asked == REAL_IDS
    saved = run.file()
    assert [c["id"] for c in saved["cases"]] == REAL_IDS and all(c["status"] == "done" for c in saved["cases"])
    assert saved["model"] == "fake-model"
    out = capsys.readouterr().out
    assert "Routing accuracy" in out and "6/6" in out and "small sample" in out
    assert "not measured" in out  # reply quality stays unmeasured


def test_a_daily_quota_429_stops_the_run_and_keeps_the_finished_cases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = Run(tmp_path, failing={"c006": fake_error(429, "RESOURCE_EXHAUSTED", DAILY_QUOTA_TEXT)})
    assert run("--yes") == 2
    assert run.asked == ["c001", "c003", "c006"]  # c007, c029, c030 were never asked
    assert [c["id"] for c in run.file()["cases"]] == ["c001", "c003"]  # the stopped case is not saved as done
    assert "daily quota" in capsys.readouterr().out.lower()


def test_the_next_day_skips_the_finished_cases_and_does_the_rest(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    first = Run(tmp_path, failing={"c006": fake_error(429, "RESOURCE_EXHAUSTED", DAILY_QUOTA_TEXT)})
    assert first("--yes") == 2
    capsys.readouterr()
    second = Run(tmp_path)
    assert second("--yes", day="2026-12-27") == 0
    assert second.asked == ["c006", "c007", "c029", "c030"]
    assert [c["id"] for c in second.file("2026-12-27")["cases"]] == ["c006", "c007", "c029", "c030"]
    assert "6/6" in capsys.readouterr().out  # the scorecard counts both days


def test_again_ignores_the_earlier_files(tmp_path: Path) -> None:
    Run(tmp_path)("--yes")
    second = Run(tmp_path)
    assert second("--yes", "--again", day="2026-12-27") == 0
    assert second.asked == REAL_IDS


def test_when_everything_is_finished_nothing_is_asked(tmp_path: Path) -> None:
    Run(tmp_path)("--yes")
    again = Run(tmp_path)
    assert again("--yes", day="2026-12-27") == 0
    assert again.asked == []


def test_a_busy_server_error_is_saved_as_error_and_retried_next_time(tmp_path: Path) -> None:
    run = Run(tmp_path, failing={"c003": fake_error(503, "UNAVAILABLE", "busy")})
    assert run("--yes") == 2  # not everything finished
    assert run.asked == REAL_IDS  # the run went on after the failed case
    saved = {c["id"]: c for c in run.file()["cases"]}
    assert saved["c003"]["status"] == "error" and saved["c003"]["error"] == "APIError"
    assert "busy" not in json.dumps(saved["c003"])  # class name only, never the message
    retry = Run(tmp_path)
    assert retry("--yes", day="2026-12-27") == 0
    assert retry.asked == ["c003"]


def test_wrong_routing_is_counted_and_turns_the_run_red(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = Run(tmp_path, wrong_route={"c007"})  # "I want a human" goes to small talk
    assert run("--yes") == 1
    saved = {c["id"]: c for c in run.file()["cases"]}
    assert saved["c007"]["routing_ok"] is False and saved["c007"]["routed"] == "respond_directly"
    assert saved["c007"]["expected_route"] == "handoff"
    assert "5/6" in capsys.readouterr().out


def test_no_api_key_gives_a_clean_message_and_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = Run(tmp_path)
    run.models_for = lambda case: (_ for _ in ()).throw(MissingApiKeyError("GOOGLE_API_KEY is not set"))  # type: ignore[method-assign, assignment]
    assert run("--yes") == 2
    assert "key" in capsys.readouterr().out.lower()


def test_too_many_requests_is_refused_before_anything_is_called(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = Run(tmp_path)
    assert run("--yes", "--max-requests", "3") == 2
    assert run.asked == []
    assert "too many" in capsys.readouterr().out.lower()


def test_limit_keeps_the_first_n_cases_to_run_and_delay_is_used_between_cases(tmp_path: Path) -> None:
    run = Run(tmp_path)
    assert run("--yes", "--limit", "2", "--delay", "7") == 0
    assert run.asked == ["c001", "c003"]
    assert run.sleeps == [7]  # one pause between two cases, none after the last


def test_reply_rules_use_only_must_not_contain() -> None:
    by_id = {c.id: c for c in load_cases(CASES_FILE)}
    case = by_id["c006"]  # the script quotes "out for delivery"; a real model may word it differently
    seen = Observed(agent="order_agent", reply_text="It is on its way.", new_refunds=[], new_handoffs=0, routed="order_agent")
    assert judge_real(case, seen).text_ok
    case = by_id["c001"]  # must_not_contain: "full refund"
    seen = Observed(agent="refund_agent", reply_text="You get a full refund.", new_refunds=[], new_handoffs=0, routed="refund_agent")
    assert not judge_real(case, seen).text_ok
