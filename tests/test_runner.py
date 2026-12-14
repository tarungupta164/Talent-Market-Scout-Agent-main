from langgraph.checkpoint.memory import MemorySaver

from scout.config import MAX_REQUEST_CHARS
from scout.graph import build_graph
from scout.models import BatchExtraction, HiringRequest, IntakeResult, SearchPlan
from scout.nodes import Deps
from scout.runner import Runner
from tests.fakes import SEARCH_CALL, FakeLLM, fake_search_tool, make_postings

CLEAR = IntakeResult(request=HiringRequest(role="Data Analyst", location="Bangalore", country="in"), is_clear=True)
VAGUE = IntakeResult(
    request=HiringRequest(role="Engineer", location="Texas", country="us"), is_clear=False, questions=["Which kind?"]
)
PLAN = SearchPlan(title_variants=["Engineer"], where="Texas", country="us", max_days_old=30, target_postings=100)


def runner(intakes, llm_extra=None):
    llm = FakeLLM(
        {IntakeResult: intakes, SearchPlan: PLAN, BatchExtraction: BatchExtraction(items=[])}, [[SEARCH_CALL]]
    )
    deps = Deps(structured=llm.structured, fetch_llm=llm.fetch, search_tool=fake_search_tool(make_postings(40)))
    return Runner(build_graph(deps, MemorySaver()))


def test_ambiguous_request_needs_input_then_finishes():
    r = runner([VAGUE, CLEAR])
    first = r.start("Engineer, Texas")
    assert first.status == "needs_input" and first.questions == ["Which kind?"]
    done = r.resume(first.thread_id, ["Software"])
    assert done.status == "done" and done.brief is not None


def test_repeated_resume_is_harmless():
    r = runner([VAGUE, CLEAR])
    first = r.start("Engineer, Texas")
    r.resume(first.thread_id, ["Software"])
    again = r.resume(first.thread_id, ["Software"])
    assert again.status == "error" and "No paused run" in again.error


def test_unknown_thread_never_starts_a_run():
    assert "No paused run" in runner([CLEAR]).resume("nope", ["x"]).error


def test_input_length_is_checked_before_any_llm_call():
    r = runner([CLEAR])
    assert r.start("x").status == "error"
    assert r.start("x" * (MAX_REQUEST_CHARS + 1)).status == "error"


def test_unexpected_exception_becomes_a_short_error():
    class Boom:
        def invoke(self, *a, **k):
            raise RuntimeError("secret app_key=abc123 leaked")

        def get_state(self, *a, **k):
            raise RuntimeError("secret app_key=abc123 leaked")

    result = Runner(Boom()).start("Data Analyst, Bangalore")
    assert result.status == "error" and "abc123" not in result.error


def test_plan_review_returns_the_plan_then_finishes_on_approval():
    r = runner([CLEAR])
    first = r.start("Data Analyst, Bangalore", review_plan=True)
    assert first.status == "needs_approval" and first.plan["title_variants"] == ["Engineer"]
    done = r.approve(first.thread_id)
    assert done.status == "done" and done.brief is not None
    assert r.approve(first.thread_id).status == "error"  # nothing left to approve
